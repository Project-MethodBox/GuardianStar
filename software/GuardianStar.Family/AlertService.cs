using System.Net.WebSockets;
using System.Text.Json;
using Android.App;
using Android.Content;
using Android.OS;
using GuardianStar.Contracts;

namespace GuardianStar.Family;

[Service(Name = "org.guardianstar.family.AlertService", Exported = false, ForegroundServiceType = Android.Content.PM.ForegroundService.TypeSpecialUse)]
public sealed class AlertService : Service
{
    private const string WatchChannel = "guardian-watch";
    private const string AlertChannel = "guardian-alert";
    private CancellationTokenSource? stop;

    public override IBinder? OnBind(Intent? intent) => null;

    public override StartCommandResult OnStartCommand(Intent? intent, StartCommandFlags flags, int startId)
    {
        var manager = (NotificationManager)GetSystemService(NotificationService)!;
        manager.CreateNotificationChannel(new NotificationChannel(WatchChannel, "守护星监护连接", NotificationImportance.Low));
        manager.CreateNotificationChannel(new NotificationChannel(AlertChannel, "守护星紧急告警", NotificationImportance.High));
        StartForeground(1, Notification(WatchChannel, "守护星", "正在接收设备事件"));
        if (stop is null)
        {
            stop = new();
            _ = KeepWatching(stop.Token);
        }
        return StartCommandResult.Sticky;
    }

    private Notification Notification(string channel, string title, string message, string? alertId = null)
    {
        var open = new Intent(this, typeof(MainActivity)).PutExtra("event_id", alertId);
        var tap = PendingIntent.GetActivity(this, alertId?.GetHashCode() ?? 0, open,
            PendingIntentFlags.Immutable | PendingIntentFlags.UpdateCurrent);
        return new Notification.Builder(this, channel)
            .SetContentTitle(title).SetContentText(message).SetSmallIcon(Android.Resource.Drawable.IcDialogAlert)
            .SetContentIntent(tap).SetAutoCancel(alertId is not null).Build();
    }

    private void Notify(TimelineItem item)
    {
        var data = item.Event.Data;
        if (item.Event.Kind == "alert" && item.AcknowledgedAtMs is null)
        {
            var label = data.TryGetProperty("sensor_type", out var sensor) ? sensor.GetString() : "";
            var text = label switch { "PHYSICAL_SOS" => "收到设备 SOS 求救", "FALL_DETECT" => "收到可能跌倒告警", _ => "收到设备安全事件" };
            ((NotificationManager)GetSystemService(NotificationService)!).Notify(
                item.Event.EventId.GetHashCode(), Notification(AlertChannel, "守护星安全告警", text, item.Event.EventId));
        }
        else if (item.Event.Kind is "memoir" or "care" or "contact_message" or "contact_call")
        {
            string subject = item.Event.Kind switch
            {
                "memoir" => "本周回忆已生成", "care" => "新的关怀提醒",
                "contact_message" => "收到一条亲情消息", _ => "长辈发起联系请求"
            };
            ((NotificationManager)GetSystemService(NotificationService)!).Notify(
                item.Event.EventId.GetHashCode(), Notification(AlertChannel, subject, "点开查看详情", item.Event.EventId));
        }
    }

    private async Task KeepWatching(CancellationToken token)
    {
        var preferences = Connection.Preferences(this);
        var bytes = new byte[8192];
        while (!token.IsCancellationRequested)
        {
            try
            {
                var connection = Connection.Load(this);
                var api = new Api(connection);
                string cursorKey = $"cursor:{connection.Server}:{connection.Device}";
                long cursor = preferences.GetLong(cursorKey, 0);
                using var socket = api.Socket();
                await socket.ConnectAsync(api.SocketEndpoint($"updates?after={cursor}"), token);
                using var message = new MemoryStream();
                while (socket.State == WebSocketState.Open && !token.IsCancellationRequested)
                {
                    var fragment = await socket.ReceiveAsync(bytes.AsMemory(), token);
                    if (fragment.MessageType == WebSocketMessageType.Close) break;
                    message.Write(bytes, 0, fragment.Count);
                    if (message.Length > 10_000_000) throw new InvalidDataException("Event too large");
                    if (!fragment.EndOfMessage) continue;
                    var item = JsonSerializer.Deserialize<TimelineItem>(message.ToArray(), Wire.Json)!;
                    message.SetLength(0);
                    Notify(item);
                    preferences.Edit()!.PutLong(cursorKey, item.Cursor)!.Apply();
                }
            }
            catch (System.OperationCanceledException) when (token.IsCancellationRequested) { return; }
            catch (Exception) { }
            try { await Task.Delay(2000, token); }
            catch (System.OperationCanceledException) { return; }
        }
    }

    public override void OnDestroy()
    {
        stop?.Cancel();
        stop?.Dispose();
        base.OnDestroy();
    }
}
