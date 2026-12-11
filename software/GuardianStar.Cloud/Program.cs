using System.Net.WebSockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading.RateLimiting;
using GuardianStar.Cloud;
using GuardianStar.Contracts;

var builder = WebApplication.CreateBuilder(args);
builder.Services.ConfigureHttpJsonOptions(options => options.SerializerOptions.PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower);
builder.Services.AddSingleton<DeviceStore>();
builder.Services.AddHttpClient();
builder.Services.AddHostedService<BackgroundDelivery>();
builder.Services.AddRateLimiter(options => options.GlobalLimiter = PartitionedRateLimiter.Create<HttpContext, string>(context =>
    RateLimitPartition.GetFixedWindowLimiter(context.Connection.RemoteIpAddress?.ToString() ?? "unknown",
        _ => new FixedWindowRateLimiterOptions { PermitLimit = 400, Window = TimeSpan.FromMinutes(1) })));
builder.WebHost.ConfigureKestrel(options => options.Limits.MaxRequestBodySize = 12 * 1024 * 1024);

var app = builder.Build();
app.UseWebSockets();
app.UseRateLimiter();
var device = app.Configuration["DeviceId"] ?? "guardian-01";
var deviceToken = app.Configuration["DeviceToken"] ?? "";
var familyToken = app.Configuration["FamilyToken"] ?? "";
if (deviceToken.Length < 24 || familyToken.Length < 24 || deviceToken == familyToken)
    throw new InvalidOperationException("Set distinct DeviceToken and FamilyToken values of at least 24 characters.");

bool IsAuthorized(HttpContext context, bool forDevice)
{
    var expected = forDevice ? deviceToken : familyToken;
    var supplied = context.Request.Headers.Authorization.ToString();
    return supplied.StartsWith("Bearer ", StringComparison.Ordinal)
        && CryptographicOperations.FixedTimeEquals(Encoding.UTF8.GetBytes(expected), Encoding.UTF8.GetBytes(supplied[7..]));
}

var group = app.MapGroup("/v1/devices/{id}");
group.AddEndpointFilter(async (context, next) =>
{
    if (context.HttpContext.Request.RouteValues["id"]?.ToString() != device)
        return Results.NotFound();
    var method = context.HttpContext.GetEndpoint()?.Metadata.GetMetadata<Role>()?.Name;
    if (!IsAuthorized(context.HttpContext, method == "device")) return Results.Unauthorized();
    return await next(context);
});

app.MapGet("/health", () => Results.Ok(new { status = "ok" }));

group.MapPost("/sync", (DeviceSync sync, DeviceStore store) =>
{
    if (sync.Events is null || sync.Events.Count > 100 || sync.Events.Any(x => x is null
        || string.IsNullOrWhiteSpace(x.EventId) || x.EventId.Length > 100 || x.TimestampMs <= 0
        || x.Data.ValueKind != JsonValueKind.Object
        || x.Kind is not ("alert" or "obstacle" or "track" or "heart_rate" or "graph" or "care"
            or "contact_message" or "contact_call" or "milestone" or "call_status" or "scene")))
        return Results.BadRequest(new { error = "Invalid event batch" });
    return Results.Ok(store.Sync(sync.Events));
}).WithMetadata(new Role("device"));

group.MapGet("/status", (DeviceStore store) => store.Status(device));
group.MapGet("/profile", (DeviceStore store) => store.Profile());
group.MapPut("/profile", (ProfileUpdate update, DeviceStore store) =>
{
    if (update.Profile.ValueKind != JsonValueKind.Object || !ProfileValid(update.Profile))
        return Results.BadRequest(new { error = "Invalid profile" });
    try { return Results.Ok(store.UpdateProfile(update.Profile, update.ProfileVersion)); }
    catch (InvalidOperationException) { return Results.Conflict(store.Profile()); }
});
group.MapGet("/events", (long? after, string? kind, long? since, long? until, DeviceStore store)
    => store.After(after ?? 0, kind, since, until));
group.MapGet("/events/{eventId}", (string eventId, DeviceStore store)
    => store.Find(eventId) is { } item ? Results.Ok(item) : Results.NotFound());
group.MapGet("/events/{eventId}/scene", (string eventId, DeviceStore store)
    => store.Scene(eventId) is { } item ? Results.Ok(item) : Results.NotFound());
group.MapPost("/events/{eventId}/ack", (string eventId, DeviceStore store)
    => store.Acknowledge(eventId) is { } item ? Results.Ok(item) : Results.NotFound());

group.MapGet("/updates", async (HttpContext context, long? after, DeviceStore store) =>
{
    if (!context.WebSockets.IsWebSocketRequest) { context.Response.StatusCode = 400; return; }
    using var socket = await context.WebSockets.AcceptWebSocketAsync();
    long cursor = after ?? 0;
    try
    {
        while (!context.RequestAborted.IsCancellationRequested && socket.State == WebSocketState.Open)
        {
            foreach (var item in store.After(cursor, null, null, null))
            {
                await socket.SendAsync(JsonSerializer.SerializeToUtf8Bytes(item, Wire.Json).AsMemory(),
                    WebSocketMessageType.Text, true, context.RequestAborted);
                cursor = item.Cursor;
            }
            await Task.Delay(500, context.RequestAborted);
        }
    }
    catch (OperationCanceledException) { }
    catch (WebSocketException) { }
});

group.MapGet("/voice", async (HttpContext context, IHttpClientFactory factory, IConfiguration config) =>
{
    if (!context.WebSockets.IsWebSocketRequest) { context.Response.StatusCode = 400; return; }
    var token = config["DeepSeekApiKey"];
    if (string.IsNullOrEmpty(token)) { context.Response.StatusCode = 503; return; }
    using var socket = await context.WebSockets.AcceptWebSocketAsync();
    await VoiceGateway.Run(socket, factory.CreateClient(), token, context.RequestAborted);
}).WithMetadata(new Role("device"));

app.Run();

static bool ProfileValid(JsonElement profile)
{
    foreach (string list in new[] { "contacts", "destinations", "guides" })
        if (profile.TryGetProperty(list, out var items) && (items.ValueKind != JsonValueKind.Array
            || items.GetArrayLength() > 100 || items.EnumerateArray().Any(item => item.ValueKind != JsonValueKind.Object))) return false;
    if (profile.TryGetProperty("taboo_terms", out var terms) && (terms.ValueKind != JsonValueKind.Array
        || terms.GetArrayLength() > 100 || terms.EnumerateArray().Any(term => term.ValueKind != JsonValueKind.String))) return false;
    if (profile.TryGetProperty("geofence", out var fence) && fence.ValueKind != JsonValueKind.Null)
    {
        if (fence.ValueKind != JsonValueKind.Object || !fence.TryGetProperty("center", out var center)
            || center.ValueKind != JsonValueKind.Object || !center.TryGetProperty("lat", out var lat)
            || !center.TryGetProperty("lon", out var lon) || lat.ValueKind != JsonValueKind.Number
            || lon.ValueKind != JsonValueKind.Number || !lat.TryGetDouble(out double latitude)
            || !lon.TryGetDouble(out double longitude) || latitude is < -90 or > 90 || longitude is < -180 or > 180
            || !fence.TryGetProperty("radius_m", out var radius) || radius.ValueKind != JsonValueKind.Number
            || !radius.TryGetInt32(out int meters) || meters < 20) return false;
    }
    if (!profile.TryGetProperty("memoir", out var settings) || settings.ValueKind == JsonValueKind.Null) return true;
    if (settings.ValueKind != JsonValueKind.Object || !settings.TryGetProperty("weekday", out var day)
        || day.ValueKind != JsonValueKind.Number || !day.TryGetInt32(out int weekday) || weekday is < 0 or > 6
        || !settings.TryGetProperty("time", out var time) || time.ValueKind != JsonValueKind.String
        || !TimeOnly.TryParseExact(time.GetString(), "HH:mm", out _)
        || !settings.TryGetProperty("timezone", out var zone) || zone.ValueKind != JsonValueKind.String) return false;
    try { TimeZoneInfo.FindSystemTimeZoneById(zone.GetString()!); return true; }
    catch (TimeZoneNotFoundException) { return false; }
    catch (InvalidTimeZoneException) { return false; }
}

public sealed record Role(string Name);
