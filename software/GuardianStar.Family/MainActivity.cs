using System.Net.WebSockets;
using System.Text.Json;
using System.Text.Json.Nodes;
using Android.App;
using Android.Content;
using Android.Content.PM;
using Android.Graphics;
using Android.Locations;
using Android.Media;
using Android.OS;
using Android.Text;
using Android.Views;
using Android.Widget;
using GuardianStar.Contracts;

namespace GuardianStar.Family;

[Activity(Label = "守护星", MainLauncher = true, Exported = true)]
public sealed class MainActivity : Activity
{
    private LinearLayout panel = null!;
    private TextView status = null!;
    private LinearLayout body = null!;
    private Api Family => new(Connection.Load(this));

    protected override void OnCreate(Bundle? bundle)
    {
        base.OnCreate(bundle);
        panel = new(this) { Orientation = Android.Widget.Orientation.Vertical };
        panel.SetPadding(24, 24, 24, 32);
        var scroll = new ScrollView(this);
        scroll.AddView(panel);
        SetContentView(scroll);
        panel.AddView(new TextView(this) { Text = "守护星", TextSize = 30 });
        status = new(this) { Text = "连接家属服务后查看长辈状态", TextSize = 16 };
        panel.AddView(status);
        Button(panel, "连接设置", Settings);
        Button(panel, "设备状态与安全告警", () => Perform(ShowDashboard));
        Button(panel, "历史轨迹", TrackPicker);
        Button(panel, "亲情配置和最后一段路", () => Perform(Profile));
        Button(panel, "回忆录与关怀记录", () => Perform(Memories));
        Button(panel, "老人手机预案", PhoneFallback);
        body = new(this) { Orientation = Android.Widget.Orientation.Vertical };
        panel.AddView(body);
        if (Intent?.GetStringExtra("event_id") is { } item)
            Perform(() => Detail(item));
    }

    private void Perform(Func<Task> run) => _ = Guard(run);

    private async Task Guard(Func<Task> run)
    {
        try { await run(); }
        catch (Exception error)
        {
            RunOnUiThread(() => status.Text = error is InvalidOperationException ? error.Message : "操作未完成，请检查网络、配置或系统权限。");
        }
    }

    private void Button(LinearLayout host, string text, Action action)
    {
        var button = new Button(this) { Text = text };
        button.Click += (_, _) => action();
        host.AddView(button);
    }

    private void Text(string value)
    {
        var text = new TextView(this) { Text = value, TextSize = 16 };
        text.SetPadding(0, 12, 0, 12);
        body.AddView(text);
    }

    private EditText Input(string label, string value, bool password = false)
    {
        Text(label);
        var edit = new EditText(this) { Text = value };
        edit.SetSingleLine(true);
        if (password) edit.InputType = InputTypes.ClassText | InputTypes.TextVariationPassword;
        body.AddView(edit);
        return edit;
    }

    private void Settings()
    {
        body.RemoveAllViews();
        var current = Connection.Load(this);
        var host = Input("服务 HTTPS 地址", current.Server);
        var device = Input("设备编号", current.Device);
        var family = Input("家属密钥", current.Token, true);
        var phone = Input("手机预案设备密钥（选填）", Connection.Load(this, true).Token, true);
        Button(body, "保存连接并开启告警通知", () => Perform(async () =>
        {
            var candidate = new Connection(host.Text!.Trim(), device.Text!.Trim(), family.Text!.Trim());
            var check = await new Api(candidate).Get<DeviceStatus>("status");
            Connection.Preferences(this).Edit()!.PutString("server", candidate.Server)!
                .PutString("device", candidate.Device)!.PutString("family_token", candidate.Token)!
                .PutString("device_token", phone.Text?.Trim())!.Apply();
            status.Text = check.Online ? "长辈设备在线" : "服务已连接，长辈设备离线";
            if (OperatingSystem.IsAndroidVersionAtLeast(33)
                && CheckSelfPermission(Android.Manifest.Permission.PostNotifications) != Permission.Granted)
                RequestPermissions([Android.Manifest.Permission.PostNotifications], 10);
            StopService(new Intent(this, typeof(AlertService)));
            StartForegroundService(new Intent(this, typeof(AlertService)));
            await ShowDashboard();
        }));
    }

    private static string Get(JsonElement node, string key, string fallback = "") =>
        node.ValueKind == JsonValueKind.Object && node.TryGetProperty(key, out var field) ? field.ToString() : fallback;

    private async Task<TimelineItem[]> History(string query)
    {
        var events = new List<TimelineItem>();
        long cursor = 0;
        while (true)
        {
            var page = await Family.Get<TimelineItem[]>($"events?after={cursor}&{query}");
            events.AddRange(page);
            if (page.Length < 100) return events.ToArray();
            cursor = page[^1].Cursor;
        }
    }

    private async Task ShowDashboard()
    {
        var state = await Family.Get<DeviceStatus>("status");
        var events = await History("");
        body.RemoveAllViews();
        Text(state.Online ? "设备在线" : "设备离线");
        if (state.HeartRate is { } heart)
            Text($"最近一次心率广播为 {Get(heart.Event.Data, "bpm")} bpm");
        foreach (var item in events.Where(x => x.Event.Kind is "alert" or "contact_call" or "contact_message").Reverse().Take(50))
            Button(body, $"{Get(item.Event.Data, "sensor_type", item.Event.Kind)} · {LocalTime(item.Event.TimestampMs)}",
                () => Perform(() => Detail(item.Event.EventId)));
    }

    private static string LocalTime(long value) => DateTimeOffset.FromUnixTimeMilliseconds(value).ToLocalTime().ToString("MM-dd HH:mm:ss");

    private async Task Detail(string id)
    {
        var item = await Family.Get<TimelineItem>($"events/{Uri.EscapeDataString(id)}");
        body.RemoveAllViews();
        Text($"{Get(item.Event.Data, "sensor_type", item.Event.Kind)} · {LocalTime(item.Event.TimestampMs)}");
        Text(Get(item.Event.Data, "content", Get(item.Event.Data, "summary", "")));
        if (item.Event.Data.TryGetProperty("position", out var position) && position.ValueKind == JsonValueKind.Object)
        {
            string lat = Get(position, "lat"), lon = Get(position, "lon");
            Text($"WGS84 {lat}, {lon}");
            Button(body, "用地图打开", () => Open(Intent.ActionView, $"geo:{lat},{lon}?q={lat},{lon}"));
        }
        var photo = Get(item.Event.Data, "photo_base64");
        if (photo.Length > 0)
        {
            var bytes = Convert.FromBase64String(photo);
            var view = new ImageView(this);
            view.SetImageBitmap(BitmapFactory.DecodeByteArray(bytes, 0, bytes.Length));
            view.SetAdjustViewBounds(true);
            body.AddView(view);
        }
        if (item.Event.Kind == "alert" && item.AcknowledgedAtMs is null)
        {
            var live = new ImageView(this);
            live.SetAdjustViewBounds(true);
            body.AddView(live);
            Button(body, "查看现场连续画面（60 秒）", () => Perform(async () =>
            {
                for (int frame = 0; frame < 30 && live.Parent is not null; frame++)
                {
                    try
                    {
                        var scene = await Family.Get<DeviceEvent>($"events/{Uri.EscapeDataString(id)}/scene");
                        var jpg = Convert.FromBase64String(Get(scene.Data, "photo_base64"));
                        live.SetImageBitmap(BitmapFactory.DecodeByteArray(jpg, 0, jpg.Length));
                    }
                    catch (HttpRequestException error) when (error.StatusCode == System.Net.HttpStatusCode.NotFound)
                    {
                        status.Text = "等待设备现场画面";
                    }
                    await Task.Delay(2000);
                }
            }));
        }
        var phone = Get(item.Event.Data, "phone");
        if (item.Event.Kind == "alert" && phone.Length == 0)
        {
            var profile = await Family.Get<ProfileUpdate>("profile");
            phone = Get(profile.Profile, "elder_phone");
        }
        if (phone.Length > 0)
            Button(body, "打开拨号器", () => Open(Intent.ActionDial, "tel:" + Uri.EscapeDataString(phone)));
        if (item.Event.Kind == "alert" && item.AcknowledgedAtMs is null)
            Button(body, "确认已响应", () => Perform(async () =>
            {
                await Family.Send<TimelineItem>(HttpMethod.Post, $"events/{Uri.EscapeDataString(id)}/ack", new { });
                await Detail(id);
            }));
        else if (item.AcknowledgedAtMs is { } stamp)
            Text($"已响应 · {LocalTime(stamp)}");
    }

    private void Open(string action, string uri)
    {
        try { StartActivity(new Intent(action, Android.Net.Uri.Parse(uri))); }
        catch (ActivityNotFoundException) { status.Text = "手机未安装可打开此入口的应用"; }
    }

    private void TrackPicker()
    {
        body.RemoveAllViews();
        var date = Input("日期（年-月-日）", DateTime.Today.ToString("yyyy-MM-dd"));
        Button(body, "读取轨迹", () => Perform(async () =>
        {
            var start = new DateTimeOffset(DateTime.ParseExact(date.Text!, "yyyy-MM-dd", null));
            var end = new DateTimeOffset(start.LocalDateTime.AddDays(1));
            var events = await History($"since={start.ToUnixTimeMilliseconds()}&until={end.ToUnixTimeMilliseconds()}");
            foreach (var child in Enumerable.Range(3, body.ChildCount - 3).Reverse()) body.RemoveViewAt(child);
            var points = events.Where(x => x.Event.Kind == "track")
                .Select(x => (x.Event.Data.GetProperty("lat").GetDouble(), x.Event.Data.GetProperty("lon").GetDouble())).ToArray();
            if (points.Length == 0) Text("当天没有收到定位数据");
            else
            {
                var track = new TrackView(this, points);
                body.AddView(track, new LinearLayout.LayoutParams(-1, 300));
                var last = events.Last(x => x.Event.Kind == "track");
                Button(body, "用地图打开最后定位", () => Open(Intent.ActionView,
                    $"geo:{Get(last.Event.Data, "lat")},{Get(last.Event.Data, "lon")}"));
            }
            foreach (var entry in events.Where(x => x.Event.Kind is "milestone" or "track").TakeLast(50))
                Text($"{LocalTime(entry.Event.TimestampMs)} · {Get(entry.Event.Data, "text", entry.Event.Kind)}");
        }));
    }

    private async Task Profile()
    {
        var original = await Family.Get<ProfileUpdate>("profile");
        var content = JsonNode.Parse(original.Profile.GetRawText())!.AsObject();
        body.RemoveAllViews();
        var home = Input("常用回家地址", Get(original.Profile, "home_address"));
        var callback = Input("长辈回拨号码", Get(original.Profile, "elder_phone"));
        var firstContact = content["contacts"] is JsonArray { Count: > 0 } contactsList ? contactsList[0] : null;
        var contact = Input("第一个家属联系人姓名", (string?)firstContact?["name"] ?? "");
        var number = Input("该联系人的号码", (string?)firstContact?["phone"] ?? "");
        var homePoint = content["home_position"] is JsonObject homeCoordinates
            ? $"{homeCoordinates["lat"]},{homeCoordinates["lon"]}" : "";
        var homeCoords = Input("回家坐标（纬度,经度，可选）", homePoint);
        var fence = content["geofence"] as JsonObject;
        var fenceText = fence?["center"] is JsonObject center
            ? $"{center["lat"]},{center["lon"]},{fence["radius_m"]}" : "";
        var geofence = Input("地理围栏（纬度,经度,半径米，可选）", fenceText);
        var day = Input("每周推送日（周日 0，周一 1，以此类推）", (string?)content["memoir"]?["weekday"]?.ToJsonString() ?? "0");
        var taboo = Input("避开话题（用逗号分隔）", content["taboo_terms"] is JsonArray terms
            ? string.Join("，", terms.Select(term => (string?)term)) : "");
        var time = Input("每周推送时间", (string?)content["memoir"]?["time"] ?? "20:00");
        var zone = Input("时区", (string?)content["memoir"]?["timezone"] ?? "Asia/Shanghai");
        var firstGuide = content["guides"] is JsonArray { Count: > 0 } guideList ? guideList[0] : null;
        var guide = Input("回家指引文字", (string?)firstGuide?["text"] ?? "");
        byte[]? newGuide = null;
        Button(body, "录制 5 秒亲情指引", () => Perform(async () =>
        {
            newGuide = await Record(5);
            if (newGuide is not null) status.Text = "已录制。保存后下发到设备。";
        }));
        Button(body, "保存并同步", () => Perform(async () =>
        {
            content["home_address"] = home.Text;
            content["elder_phone"] = callback.Text;
            content["home_position"] = ParsePoint(homeCoords.Text, false);
            content["geofence"] = ParsePoint(geofence.Text, true);
            if (!string.IsNullOrWhiteSpace(contact.Text))
            {
                var contacts = content["contacts"] as JsonArray ?? new JsonArray();
                if (contacts.Count == 0) contacts.Add(new JsonObject { ["id"] = "primary" });
                contacts[0]!["name"] = contact.Text;
                contacts[0]!["phone"] = number.Text;
                if (contacts.Parent is null) content["contacts"] = contacts;
            }
            var guides = content["guides"] as JsonArray ?? new JsonArray();
            if (guides.Count == 0) guides.Add(new JsonObject { ["id"] = "home" });
            guides[0]!["text"] = guide.Text;
            if (newGuide is not null) guides[0]!["audio_base64"] = Convert.ToBase64String(newGuide);
            if (guides.Parent is null) content["guides"] = guides;
            content["taboo_terms"] = JsonSerializer.SerializeToNode((taboo.Text ?? "").Split(['，', ','],
                StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries));
            content["memoir"] = new JsonObject { ["weekday"] = int.Parse(day.Text!), ["time"] = time.Text, ["timezone"] = zone.Text };
            var payload = new ProfileUpdate(JsonSerializer.SerializeToElement(content), original.ProfileVersion);
            await Family.Send<ProfileUpdate>(HttpMethod.Put, "profile", payload);
            status.Text = "配置已保存";
            await Profile();
        }));
    }

    private static JsonObject? ParsePoint(string? value, bool fence)
    {
        if (string.IsNullOrWhiteSpace(value)) return null;
        var fields = value.Split([',', '，'], StringSplitOptions.TrimEntries);
        var culture = System.Globalization.CultureInfo.InvariantCulture;
        if (fields.Length != (fence ? 3 : 2)
            || !double.TryParse(fields[0], culture, out double lat)
            || !double.TryParse(fields[1], culture, out double lon)
            || !double.IsFinite(lat) || !double.IsFinite(lon) || lat is < -90 or > 90 || lon is < -180 or > 180)
            throw new InvalidOperationException("请使用 WGS84 纬度、经度，并用逗号分隔。");
        var point = new JsonObject { ["lat"] = lat, ["lon"] = lon };
        if (!fence) return point;
        if (!int.TryParse(fields[2], out int meters) || meters < 20)
            throw new InvalidOperationException("围栏半径需填写至少 20 米。");
        return new JsonObject { ["center"] = point, ["radius_m"] = meters };
    }

    private async Task Memories()
    {
        var events = await History("");
        body.RemoveAllViews();
        var filter = Input("按年代或人物搜索", "");
        Button(body, "筛选回忆", () =>
        {
            for (int i = body.ChildCount - 1; i >= 3; i--) body.RemoveViewAt(i);
            foreach (var item in events.Where(x => x.Event.Kind is "memoir" or "care").Reverse())
            {
                if (!item.Event.Data.ToString().Contains(filter.Text ?? "", StringComparison.OrdinalIgnoreCase)) continue;
                Text($"{LocalTime(item.Event.TimestampMs)} · {Get(item.Event.Data, "title", "关怀提醒")}");
                if (item.Event.Data.TryGetProperty("memories", out var memories))
                    foreach (var node in memories.EnumerateArray())
                    {
                        node.TryGetProperty("attributes", out var attributes);
                        Text(Get(node, "canonical_name") + "  " + Get(attributes, "summary"));
                    }
                else Text(Get(item.Event.Data, "summary"));
            }
        });
    }

    private void PhoneFallback()
    {
        body.RemoveAllViews();
        Text("设备无法使用时，可用手机发送 SOS 或测试语音转写。");
        Button(body, "允许预案读取手机位置", () => RequestPermissions(
            [Android.Manifest.Permission.AccessFineLocation, Android.Manifest.Permission.AccessCoarseLocation], 12));
        var sos = new Button(this) { Text = "长按 2 秒发送手机 SOS" };
        body.AddView(sos);
        var held = new Handler(Looper.MainLooper!);
        var submit = new Java.Lang.Runnable(() => Perform(PhoneSos));
        sos.Touch += (_, args) =>
        {
            if (args.Event!.Action == MotionEventActions.Down) held.PostDelayed(submit, 2000);
            if (args.Event.Action is MotionEventActions.Up or MotionEventActions.Cancel) held.RemoveCallbacks(submit);
            args.Handled = true;
        };
        Button(body, "手机录音转写", () => Perform(async () =>
        {
            var wav = await Record(5);
            if (wav is null) return;
            var api = new Api(Connection.Load(this, true));
            using var socket = api.Socket();
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(40));
            await socket.ConnectAsync(api.SocketEndpoint("voice"), timeout.Token);
            await socket.SendAsync(wav.AsMemory(44), WebSocketMessageType.Binary, true, timeout.Token);
            await socket.SendAsync("end"u8.ToArray().AsMemory(), WebSocketMessageType.Text, true, timeout.Token);
            byte[] buffer = new byte[8192];
            var result = await socket.ReceiveAsync(buffer.AsMemory(), timeout.Token);
            using var parsed = JsonDocument.Parse(buffer.AsMemory(0, result.Count));
            Text(Get(parsed.RootElement, "text", "转写暂不可用"));
        }));
        Button(body, "重试未发送的手机 SOS", () => Perform(SendPhoneAlerts));
    }

    private async Task PhoneSos()
    {
        var locationManager = (LocationManager)GetSystemService(LocationService)!;
        object? point = null;
        if (CheckSelfPermission(Android.Manifest.Permission.AccessCoarseLocation) == Permission.Granted)
        {
            var location = locationManager.GetLastKnownLocation(LocationManager.GpsProvider)
                           ?? locationManager.GetLastKnownLocation(LocationManager.NetworkProvider);
            if (location is not null && DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - location.Time < 30_000)
                point = new { lat = location.Latitude, lon = location.Longitude };
        }
        var data = JsonSerializer.SerializeToElement(new
        {
            sensor_type = "PHYSICAL_SOS", source = "phone", risk_level = "CRITICAL",
            is_confirmed = true, position = point, metrics = new { held_ms = 2000 }
        });
        var item = new DeviceEvent(Guid.NewGuid().ToString("N"), "alert", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), data);
        var prefs = Connection.Preferences(this);
        var pending = JsonSerializer.Deserialize<List<DeviceEvent>>(prefs.GetString("phone_outbox", "[]")!, Wire.Json)!;
        pending.Add(item);
        prefs.Edit()!.PutString("phone_outbox", JsonSerializer.Serialize(pending, Wire.Json))!.Commit();
        status.Text = "SOS 已保存，正在上传";
        await SendPhoneAlerts();
    }

    private async Task SendPhoneAlerts()
    {
        var prefs = Connection.Preferences(this);
        var pending = JsonSerializer.Deserialize<List<DeviceEvent>>(prefs.GetString("phone_outbox", "[]")!, Wire.Json)!;
        if (pending.Count == 0) return;
        try
        {
            var reply = await new Api(Connection.Load(this, true)).Send<SyncReply>(HttpMethod.Post, "sync", new DeviceSync(pending.Take(100).ToArray()));
            pending.RemoveAll(item => reply.Accepted.Contains(item.EventId));
            prefs.Edit()!.PutString("phone_outbox", JsonSerializer.Serialize(pending, Wire.Json))!.Commit();
            status.Text = pending.Count == 0 ? "手机 SOS 已上传" : "仍有 SOS 待上传";
        }
        catch (HttpRequestException) { status.Text = "SOS 已保存在手机，联网后可重试"; }
    }

    private async Task<byte[]?> Record(int seconds)
    {
        if (CheckSelfPermission(Android.Manifest.Permission.RecordAudio) != Permission.Granted)
        {
            RequestPermissions([Android.Manifest.Permission.RecordAudio], 11);
            return null;
        }
        return await Task.Run(() =>
        {
            const int rate = 16000;
            int minimum = AudioRecord.GetMinBufferSize(rate, ChannelIn.Mono, Android.Media.Encoding.Pcm16bit);
            using var record = new AudioRecord(AudioSource.VoiceRecognition, rate, ChannelIn.Mono, Android.Media.Encoding.Pcm16bit, Math.Max(8192, minimum));
            byte[] pcm = new byte[rate * seconds * 2];
            record.StartRecording();
            try
            {
                for (int offset = 0; offset < pcm.Length;)
                {
                    int count = record.Read(pcm, offset, Math.Min(4096, pcm.Length - offset));
                    if (count <= 0) throw new IOException("Capture failed");
                    offset += count;
                }
            }
            finally { record.Stop(); }
            using var wav = new MemoryStream();
            using var writer = new BinaryWriter(wav, System.Text.Encoding.ASCII, leaveOpen: true);
            writer.Write("RIFF"u8); writer.Write(pcm.Length + 36); writer.Write("WAVEfmt "u8);
            writer.Write(16); writer.Write((short)1); writer.Write((short)1); writer.Write(rate); writer.Write(rate * 2);
            writer.Write((short)2); writer.Write((short)16); writer.Write("data"u8); writer.Write(pcm.Length); writer.Write(pcm);
            return wav.ToArray();
        });
    }
}

internal sealed class TrackView(Context context, (double Lat, double Lon)[] points) : View(context)
{
    protected override void OnDraw(Canvas canvas)
    {
        base.OnDraw(canvas);
        double minLat = points.Min(x => x.Lat), minLon = points.Min(x => x.Lon);
        double latSpan = Math.Max(.00001, points.Max(x => x.Lat) - minLat);
        double lonSpan = Math.Max(.00001, points.Max(x => x.Lon) - minLon);
        using var stroke = new Paint { Color = Color.Rgb(18, 117, 96), StrokeWidth = 6, AntiAlias = true };
        float X(double lon) => 20 + (float)((lon - minLon) / lonSpan) * Math.Max(1, Width - 40);
        float Y(double lat) => Height - 20 - (float)((lat - minLat) / latSpan) * Math.Max(1, Height - 40);
        for (int i = 1; i < points.Length; i++)
            canvas.DrawLine(X(points[i - 1].Lon), Y(points[i - 1].Lat), X(points[i].Lon), Y(points[i].Lat), stroke);
        canvas.DrawCircle(X(points[^1].Lon), Y(points[^1].Lat), 9, stroke);
    }
}
