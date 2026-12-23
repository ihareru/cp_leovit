using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class ResourceLauncher
{
    // Only the exact demo URIs are accepted. Never pass a browser-supplied
    // path, option or command to Explorer or a command interpreter.
    private static string ResolveFolder(string uri)
    {
        switch (uri)
        {
            case "leovit-resource://open/common":
                return @"\\air\common";

            case "leovit-resource://open/exchange":
                return @"\\air\exchange";

            case "leovit-resource://open/latvia":
                return @"\\air\Экспорт\Латвия";

            default:
                return null;
        }
    }

    private static int Error(string message)
    {
        MessageBox.Show(message, "Leovit Resource Launcher",
            MessageBoxButtons.OK, MessageBoxIcon.Warning);
        return 1;
    }

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length != 1)
            return Error("Недопустимый формат ссылки.");

        string folder = ResolveFolder(args[0]);
        if (folder == null)
            return Error("Неизвестный корпоративный ресурс.");

        try
        {
            string windows = Path.GetDirectoryName(
                Environment.GetFolderPath(Environment.SpecialFolder.System));
            string explorer = Path.Combine(windows, "explorer.exe");

            ProcessStartInfo startInfo = new ProcessStartInfo(
                explorer, "\"" + folder + "\"");
            startInfo.UseShellExecute = false;

            Process.Start(startInfo);
            return 0;
        }
        catch (Exception ex)
        {
            return Error("Не удалось запустить Проводник.\n" + ex.Message);
        }
    }
}
