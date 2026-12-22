
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace LeovitResource
{
    internal static class Program
    {
        private static readonly Dictionary<string, string> Resources =
            new Dictionary<string, string>(
                StringComparer.OrdinalIgnoreCase)
            {
                { "common", @"\\air\common" },
                { "exchange", @"\\air\exchange" },
                { "latvia", @"\\air\Экспорт\Латвия" }
            };

        [STAThread]
        private static void Main(string[] args)
        {
            try
            {
                if (args.Length != 1)
                {
                    ShowError("Не указан сетевой ресурс.");
                    return;
                }

                Uri uri;

                if (!Uri.TryCreate(
                    args[0],
                    UriKind.Absolute,
                    out uri))
                {
                    ShowError("Некорректная ссылка.");
                    return;
                }

                if (!string.Equals(
                        uri.Scheme,
                        "leovit-resource",
                        StringComparison.OrdinalIgnoreCase)
                    || !string.Equals(
                        uri.Host,
                        "open",
                        StringComparison.OrdinalIgnoreCase)
                    || uri.Query.Length != 0
                    || uri.Fragment.Length != 0
                    || uri.UserInfo.Length != 0
                    || uri.Port != -1)
                {
                    ShowError("Недопустимый формат ссылки.");
                    return;
                }

                string resourceId =
                    uri.AbsolutePath.Trim('/');

                string networkPath;

                if (!Resources.TryGetValue(
                    resourceId,
                    out networkPath))
                {
                    ShowError("Неизвестный сетевой ресурс.");
                    return;
                }

                string explorerPath = Path.Combine(
                    Environment.GetFolderPath(
                        Environment.SpecialFolder.Windows),
                    "explorer.exe");

                ProcessStartInfo startInfo =
                    new ProcessStartInfo();

                startInfo.FileName = explorerPath;
                startInfo.Arguments =
                    "\"" + networkPath + "\"";

                startInfo.UseShellExecute = false;

                Process.Start(startInfo);
            }
            catch (Exception ex)
            {
                ShowError(
                    "Не удалось открыть ресурс.\n\n"
                    + ex.Message);
            }
        }

        private static void ShowError(string message)
        {
            MessageBox.Show(
                message,
                "Leovit — Корпоративные ресурсы",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning);
        }
    }
}
