using System;
using System.Threading.Tasks;
using Azure.Storage.Blobs;

namespace AzureCostReviewDemo
{
    class Program
    {
        static async Task Main(string[] args)
        {
            Console.WriteLine("Starting Azure Blob upload test...");

            // Optimized: reuse clients + parallelize uploads
            var blobServiceClient = new BlobServiceClient("UseDevelopmentStorage=true");
            var containerClient = blobServiceClient.GetBlobContainerClient("test-container");

            var tasks = new Task[3];
            for (int i = 0; i < 3; i++)
            {
                var blobClient = containerClient.GetBlobClient($"file{i}.txt");
                tasks[i] = blobClient.UploadAsync(
                    BinaryData.FromString("optimized upload"),
                    overwrite: true
                );
            }
            await Task.WhenAll(tasks);

            Console.WriteLine("Upload test completed efficiently.");
        }
    }
}
