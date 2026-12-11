using System.Net.WebSockets;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using GuardianStar.Contracts;

namespace GuardianStar.Cloud;

internal static class VoiceGateway
{
    public static async Task Run(WebSocket socket, HttpClient client, string token, CancellationToken cancellationToken)
    {
        using var buffer = new MemoryStream();
        var chunk = new byte[8192];
        try
        {
            while (socket.State == WebSocketState.Open)
            {
                var part = await socket.ReceiveAsync(chunk.AsMemory(), cancellationToken);
                if (part.MessageType == WebSocketMessageType.Close) return;
                if (part.MessageType == WebSocketMessageType.Binary)
                {
                    buffer.Write(chunk, 0, part.Count);
                    if (buffer.Length > 3_840_000)
                    {
                        await Reply(socket, new { error = "audio_too_long" }, cancellationToken);
                        return;
                    }
                    continue;
                }
                if (!part.EndOfMessage || !chunk.AsSpan(0, part.Count).SequenceEqual("end"u8)
                    || buffer.Length == 0 || buffer.Length % 2 != 0)
                {
                    await Reply(socket, new { error = "invalid_pcm" }, cancellationToken);
                    return;
                }
                var wav = new MemoryStream();
                using (var writer = new BinaryWriter(wav, Encoding.ASCII, leaveOpen: true))
                {
                    writer.Write("RIFF"u8); writer.Write((int)buffer.Length + 36); writer.Write("WAVEfmt "u8);
                    writer.Write(16); writer.Write((short)1); writer.Write((short)1);
                    writer.Write(16000); writer.Write(32000); writer.Write((short)2); writer.Write((short)16);
                    writer.Write("data"u8); writer.Write((int)buffer.Length);
                }
                buffer.WriteTo(wav);
                wav.Position = 0;
                using var form = new MultipartFormDataContent();
                var audio = new StreamContent(wav);
                audio.Headers.ContentType = new MediaTypeHeaderValue("audio/wav");
                form.Add(audio, "file", "speech.wav");
                using var request = new HttpRequestMessage(HttpMethod.Post, "https://api.deepseek.com/v1/tools/asr") { Content = form };
                request.Headers.Authorization = new("Bearer", token);
                client.Timeout = TimeSpan.FromSeconds(35);
                using var response = await client.SendAsync(request, cancellationToken);
                if (!response.IsSuccessStatusCode)
                {
                    await Reply(socket, new { error = "asr_unavailable", status = (int)response.StatusCode }, cancellationToken);
                    return;
                }
                using var decoded = JsonDocument.Parse(await response.Content.ReadAsStreamAsync(cancellationToken));
                await Reply(socket, new { text = decoded.RootElement.GetProperty("text").GetString() }, cancellationToken);
                await socket.CloseAsync(WebSocketCloseStatus.NormalClosure, "done", cancellationToken);
                return;
            }
        }
        catch (OperationCanceledException) { }
        catch (WebSocketException) { }
        catch (HttpRequestException)
        {
            if (socket.State == WebSocketState.Open)
                await Reply(socket, new { error = "asr_unavailable" }, cancellationToken);
        }
    }

    private static ValueTask Reply(WebSocket socket, object value, CancellationToken token)
        => socket.SendAsync(JsonSerializer.SerializeToUtf8Bytes(value, Wire.Json).AsMemory(), WebSocketMessageType.Text, true, token);
}
