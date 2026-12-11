using System.Net.Http.Json;
using GuardianStar.Contracts;

namespace GuardianStar.Cloud;

public sealed class BackgroundDelivery(DeviceStore store, IConfiguration config, IHttpClientFactory factory,
    ILogger<BackgroundDelivery> log) : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(2));
        do
        {
            try
            {
                store.CreateMemoir(DateTimeOffset.UtcNow);
                if (Uri.TryCreate(config["AlertWebhook"], UriKind.Absolute, out var endpoint) && endpoint.Scheme == "https")
                {
                    using var client = factory.CreateClient();
                    client.Timeout = TimeSpan.FromSeconds(3);
                    foreach (var item in store.PendingWebhooks())
                    {
                        using var request = new HttpRequestMessage(HttpMethod.Post, endpoint)
                        {
                            Content = JsonContent.Create(item, options: Wire.Json)
                        };
                        request.Headers.TryAddWithoutValidation("Idempotency-Key", item.Event.EventId);
                        if (config["AlertWebhookToken"] is { Length: > 0 } secret)
                            request.Headers.Authorization = new("Bearer", secret);
                        using var response = await client.SendAsync(request, stoppingToken);
                        if (response.IsSuccessStatusCode)
                            store.WebhookSent(item.Event.EventId);
                    }
                }
            }
            catch (Exception error) when (error is not OperationCanceledException || !stoppingToken.IsCancellationRequested)
            {
                log.LogWarning("Background delivery failed ({ErrorType})", error.GetType().Name);
            }
        } while (await timer.WaitForNextTickAsync(stoppingToken));
    }
}
