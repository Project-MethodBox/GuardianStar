using System.Text.Json;
using GuardianStar.Contracts;

namespace GuardianStar.Cloud;

public sealed class DeviceStore
{
    private readonly string path;
    private readonly Lock gate = new();
    private State state;

    public DeviceStore(IConfiguration config)
    {
        path = Path.GetFullPath(config["StatePath"] ?? "state/guardianstar.json");
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        state = File.Exists(path)
            ? JsonSerializer.Deserialize<State>(File.ReadAllBytes(path), Wire.Json) ?? throw new InvalidDataException("Invalid device store")
            : new();
    }

    private static long Now => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();

    private void Save()
    {
        string temp = path + ".new";
        try
        {
            using (var file = new FileStream(temp, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                JsonSerializer.Serialize(file, state, Wire.Json);
                file.Flush(true);
            }
            File.Move(temp, path, true);
        }
        catch
        {
            state = File.Exists(path)
                ? JsonSerializer.Deserialize<State>(File.ReadAllBytes(path), Wire.Json)!
                : new();
            throw;
        }
    }

    private void Append(DeviceEvent item)
    {
        if (state.Ids.Add(item.EventId))
            state.Items.Add(new TimelineItem(++state.Cursor, item, null));
    }

    public SyncReply Sync(IReadOnlyList<DeviceEvent> events)
    {
        lock (gate)
        {
            foreach (var item in events)
            {
                if (item.Kind == "scene")
                {
                    if (item.Data.TryGetProperty("alert_id", out var key)
                        && key.ValueKind == JsonValueKind.String
                        && item.Data.TryGetProperty("photo_base64", out var image)
                        && image.ValueKind == JsonValueKind.String && image.GetString()!.Length <= 700_000
                        && state.Items.Any(value => value.Event.EventId == key.GetString()
                            && value.Event.Kind == "alert" && value.AcknowledgedAtMs is null)
                        && (!state.Scenes.TryGetValue(key.GetString()!, out var previous)
                            || previous.TimestampMs < item.TimestampMs))
                        state.Scenes[key.GetString()!] = item;
                }
                else if (item.Kind == "graph")
                    Append(item with { Data = FilterGraph(item.Data) });
                else
                    Append(item);
            }
            state.LastSeenMs = Now;
            Save();
            return new(events.Select(x => x.EventId).ToArray(),
                state.Items.Where(x => x.AcknowledgedAtMs.HasValue).Select(x => x.Event.EventId).ToArray(),
                state.Profile, state.ProfileVersion);
        }
    }

    private JsonElement FilterGraph(JsonElement data)
    {
        var taboo = state.Profile.TryGetProperty("taboo_terms", out var terms)
            ? terms.EnumerateArray().Select(term => term.GetString()!).Where(term => term.Length > 0).ToArray() : [];
        var nodes = data.TryGetProperty("nodes", out var nodeArray) && nodeArray.ValueKind == JsonValueKind.Array
            ? nodeArray.EnumerateArray().Where(node => node.ValueKind == JsonValueKind.Object
                && node.TryGetProperty("node_id", out var id) && id.ValueKind == JsonValueKind.String
                && !taboo.Any(term => node.ToString().Contains(term))
                && (!node.TryGetProperty("attributes", out var attributes) || attributes.ValueKind != JsonValueKind.Object
                    || !attributes.TryGetProperty("is_taboo", out var flag) || flag.ValueKind != JsonValueKind.True)).ToArray() : [];
        var ids = nodes.Select(node => node.GetProperty("node_id").GetString()).ToHashSet();
        var edges = data.TryGetProperty("edges", out var edgeArray) && edgeArray.ValueKind == JsonValueKind.Array
            ? edgeArray.EnumerateArray().Where(edge => edge.ValueKind == JsonValueKind.Object
                && edge.TryGetProperty("source_id", out var a) && a.ValueKind == JsonValueKind.String && ids.Contains(a.GetString())
                && edge.TryGetProperty("target_id", out var b) && b.ValueKind == JsonValueKind.String && ids.Contains(b.GetString())
                && !taboo.Any(term => edge.ToString().Contains(term))).ToArray() : [];
        return JsonSerializer.SerializeToElement(new { nodes, edges }, Wire.Json);
    }

    public DeviceEvent? Scene(string id)
    {
        lock (gate) return state.Scenes.GetValueOrDefault(id);
    }

    public ProfileUpdate Profile()
    {
        lock (gate) return new(state.Profile, state.ProfileVersion);
    }

    public ProfileUpdate UpdateProfile(JsonElement profile, long version)
    {
        lock (gate)
        {
            if (version != state.ProfileVersion)
                throw new InvalidOperationException("Profile version conflict");
            state.Profile = profile.Clone();
            state.ProfileVersion++;
            Save();
            return new(state.Profile, state.ProfileVersion);
        }
    }

    public TimelineItem[] After(long cursor, string? kind, long? since, long? until)
    {
        lock (gate)
            return state.Items.Where(item => item.Cursor > cursor
                  && (kind is null || item.Event.Kind == kind)
                  && (since is null || item.Event.TimestampMs >= since)
                  && (until is null || item.Event.TimestampMs < until))
                .Take(100).ToArray();
    }

    public TimelineItem? Find(string id)
    {
        lock (gate) return state.Items.Find(x => x.Event.EventId == id);
    }

    public TimelineItem? Acknowledge(string id)
    {
        lock (gate)
        {
            int index = state.Items.FindIndex(x => x.Event.EventId == id && x.Event.Kind == "alert");
            if (index < 0) return null;
            var original = state.Items[index];
            if (original.AcknowledgedAtMs.HasValue) return original;
            var updated = original with { AcknowledgedAtMs = Now };
            state.Items[index] = updated;
            state.Scenes.Remove(id);
            Append(new DeviceEvent(Guid.NewGuid().ToString("N"), "alert_ack", Now,
                JsonSerializer.SerializeToElement(new { alert_id = id }, Wire.Json)));
            Save();
            return updated;
        }
    }

    public DeviceStatus Status(string deviceId)
    {
        lock (gate)
            return new(deviceId, state.LastSeenMs, Now - state.LastSeenMs < 30_000,
                state.Items.FindLast(x => x.Event.Kind == "heart_rate"));
    }

    public TimelineItem[] PendingWebhooks()
    {
        lock (gate)
            return state.Items.Where(x => !state.WebhookDelivered.Contains(x.Event.EventId)
                && ((x.Event.Kind == "alert" && x.Event.Data.TryGetProperty("risk_level", out var risk)
                    && risk.ValueKind == JsonValueKind.String && risk.GetString() == "CRITICAL") || x.Event.Kind == "care"))
                .Take(20).ToArray();
    }

    public void WebhookSent(string id)
    {
        lock (gate)
        {
            state.WebhookDelivered.Add(id);
            Save();
        }
    }

    public void CreateMemoir(DateTimeOffset utc)
    {
        lock (gate)
        {
            if (!state.Profile.TryGetProperty("memoir", out var schedule)) return;
            if (!schedule.TryGetProperty("weekday", out var day) || !schedule.TryGetProperty("time", out var time)
                || !schedule.TryGetProperty("timezone", out var zone)) return;
            var local = TimeZoneInfo.ConvertTime(utc, TimeZoneInfo.FindSystemTimeZoneById(zone.GetString()!));
            if ((int)local.DayOfWeek != day.GetInt32() || TimeOnly.FromDateTime(local.DateTime) < TimeOnly.Parse(time.GetString()!))
                return;
            string id = $"memoir-{local:yyyy-MM-dd}";
            if (state.Ids.Contains(id)) return;
            long from = utc.AddDays(-7).ToUnixTimeMilliseconds();
            string[] taboo = state.Profile.TryGetProperty("taboo_terms", out var terms)
                ? terms.EnumerateArray().Select(x => x.GetString()!).ToArray() : [];
            var memories = state.Items.Where(x => x.Event.Kind == "graph" && x.Event.TimestampMs >= from)
                .Where(x => x.Event.Data.TryGetProperty("nodes", out _))
                .SelectMany(x => x.Event.Data.GetProperty("nodes").EnumerateArray())
                .Where(x => !taboo.Any(word => !string.IsNullOrWhiteSpace(word) && x.ToString().Contains(word)))
                .Where(x => !x.TryGetProperty("attributes", out var attributes) || attributes.ValueKind != JsonValueKind.Object
                            || !attributes.TryGetProperty("is_taboo", out var prohibited) || prohibited.ValueKind != JsonValueKind.True)
                .Where(x => x.TryGetProperty("canonical_name", out _) && x.TryGetProperty("node_type", out _))
                .Reverse().DistinctBy(x => (x.GetProperty("node_type").ToString(), x.GetProperty("canonical_name").ToString()))
                .Take(24).ToArray();
            if (memories.Length == 0) return;
            Append(new DeviceEvent(id, "memoir", utc.ToUnixTimeMilliseconds(),
                JsonSerializer.SerializeToElement(new { title = "本周回忆", memories }, Wire.Json)));
            Save();
        }
    }

    public sealed class State
    {
        public long LastSeenMs { get; set; }
        public long ProfileVersion { get; set; }
        public long Cursor { get; set; }
        public JsonElement Profile { get; set; } = JsonSerializer.SerializeToElement(new { });
        public HashSet<string> Ids { get; set; } = [];
        public List<TimelineItem> Items { get; set; } = [];
        public Dictionary<string, DeviceEvent> Scenes { get; set; } = [];
        public HashSet<string> WebhookDelivered { get; set; } = [];
    }
}
