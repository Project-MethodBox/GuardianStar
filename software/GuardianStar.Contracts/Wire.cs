using System.Text.Json;
using System.Text.Json.Serialization;

namespace GuardianStar.Contracts;

public static class Wire
{
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower
    };
}

public sealed record DeviceEvent(string EventId, string Kind, long TimestampMs, JsonElement Data);
public sealed record TimelineItem(long Cursor, DeviceEvent Event, long? AcknowledgedAtMs);
public sealed record DeviceSync(IReadOnlyList<DeviceEvent> Events);
public sealed record SyncReply(IReadOnlyList<string> Accepted, IReadOnlyList<string> Acknowledged,
    JsonElement Profile, long ProfileVersion);
public sealed record DeviceStatus(string DeviceId, long LastSeenMs, bool Online, TimelineItem? HeartRate);
public sealed record ProfileUpdate(JsonElement Profile, long ProfileVersion);
