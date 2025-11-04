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

            // Inefficient pattern (intentionally bad)
            var blobServiceClient = new BlobServiceClient("UseDevelopmentStorage=true");
            var containerClient = blobServiceClient.GetBlobContainerClient("test-container");

            for (int i = 0; i < 3; i++)
            {
                var blobClient = containerClient.GetBlobClient($"file{i}.txt");
                await blobClient.UploadAsync(BinaryData.FromString("test content"), overwrite: true);
            }

            Console.WriteLine("Upload test completed.");
        }
    }
}
