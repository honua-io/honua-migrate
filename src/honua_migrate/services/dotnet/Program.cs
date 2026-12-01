using System.Net.Http.Headers;
using System.Text.Json;
using System.Text.Json.Serialization;
using Honua.Sdk.Admin;
using Honua.Sdk.Admin.Exceptions;
using Honua.Sdk.Admin.Models;

// Private stdin/stdout protocol for honua-migrate. Errors must never echo a request or body.
try
{
    using var input = await JsonDocument.ParseAsync(Console.OpenStandardInput());
    var envelope = input.RootElement;
    var target = new Uri(envelope.GetProperty("target").GetString()!.TrimEnd('/') + "/");
    using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false })
    {
        BaseAddress = target,
        Timeout = Timeout.InfiniteTimeSpan
    };
    var apiKey = envelope.GetProperty("apiKey").GetString();
    if (!string.IsNullOrEmpty(apiKey))
    {
        http.DefaultRequestHeaders.Add("X-API-Key", apiKey);
    }
    http.DefaultRequestHeaders.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));
    var admin = new HonuaAdminClient(http);
    var payload = envelope.GetProperty("payload");
    var options = new JsonSerializerOptions { UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow };
    object result = args switch
    {
        ["start"] => await admin.StartGeoservicesImportAsync(payload.Deserialize<GeoservicesStartImportRequest>(options)!),
        ["status"] => await admin.GetGeoservicesImportJobStatusAsync(payload.GetProperty("jobId").GetString()!),
        _ => throw new ArgumentException("Unknown operation.")
    };
    Console.WriteLine(JsonSerializer.Serialize(result));
    return 0;
}
catch (HonuaAdminApiException ex)
{
    Console.WriteLine(JsonSerializer.Serialize(new { httpStatus = (int)ex.StatusCode }));
}
catch (HttpRequestException)
{
    Console.WriteLine("""{"transportError":true}""");
}
catch (Exception)
{
    Console.WriteLine("""{"invalidResponse":true}""");
}
return 1;
