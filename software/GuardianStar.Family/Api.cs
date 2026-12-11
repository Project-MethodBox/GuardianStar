using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Text.Json;
using Android.Content;
using GuardianStar.Contracts;

namespace GuardianStar.Family;

internal sealed record Connection(string Server, string Device, string Token)
{
    public Uri Endpoint(string path)
    {
        var host = new Uri(Server.TrimEnd('/') + "/", UriKind.Absolute);
        if (host.Scheme != "https" || host.UserInfo.Length != 0)
            throw new ArgumentException("服务器须使用 HTTPS");
        return new Uri(host, $"v1/devices/{Uri.EscapeDataString(Device)}/{path}");
    }

    public static ISharedPreferences Preferences(Context context) =>
        context.GetSharedPreferences("guardian-connection", FileCreationMode.Private)!;

    public static Connection Load(Context context, bool phone = false)
    {
        var preferences = Preferences(context);
        return new(preferences.GetString("server", "")!, preferences.GetString("device", "guardian-01")!,
            preferences.GetString(phone ? "device_token" : "family_token", "")!);
    }
}

internal sealed class Api(Connection connection)
{
    private static readonly HttpClient Http = new(new HttpClientHandler { AllowAutoRedirect = false })
    { Timeout = TimeSpan.FromSeconds(12) };

    public async Task<T> Get<T>(string path, CancellationToken token = default) =>
        await Send<T>(HttpMethod.Get, path, null, token);

    public async Task<T> Send<T>(HttpMethod method, string path, object? content, CancellationToken token = default)
    {
        using var request = new HttpRequestMessage(method, connection.Endpoint(path));
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", connection.Token);
        if (content is not null)
            request.Content = JsonContent.Create(content, options: Wire.Json);
        using var response = await Http.SendAsync(request, token);
        if (response.StatusCode == HttpStatusCode.Conflict)
            throw new InvalidOperationException("家属配置已更新，请重新加载后再保存。");
        response.EnsureSuccessStatusCode();
        return (await response.Content.ReadFromJsonAsync<T>(Wire.Json, token))!;
    }

    public ClientWebSocket Socket()
    {
        var socket = new ClientWebSocket();
        socket.Options.SetRequestHeader("Authorization", "Bearer " + connection.Token);
        return socket;
    }

    public Uri SocketEndpoint(string path) => new UriBuilder(connection.Endpoint(path)) { Scheme = "wss" }.Uri;
}
