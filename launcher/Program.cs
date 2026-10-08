using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

internal static class Program
{
    private static string Quote(string value)
    {
        if (value.IndexOf('"') >= 0) throw new ArgumentException("Arguments cannot contain quote characters.");
        return "\"" + value.TrimEnd('\\') + "\"";
    }

    [STAThread]
    private static void Main(string[] args)
    {
        try
        {
            string build = AppDomain.CurrentDomain.BaseDirectory;
            string root = Path.GetFullPath(Path.Combine(build, ".."));
            string python = File.ReadAllText(Path.Combine(build, "python.path")).Trim();
            if (!File.Exists(python)) throw new FileNotFoundException("Python moved. Run Build-Launcher.ps1 again.", python);
            string temp = Path.Combine(root, "workspace", "temp");
            Directory.CreateDirectory(temp);
            var arguments = new StringBuilder("-B -m llmaker.server");
            foreach (string arg in args) arguments.Append(" ").Append(Quote(arg));
            var info = new ProcessStartInfo(python, arguments.ToString());
            info.WorkingDirectory = root;
            info.UseShellExecute = false; // Child inherits MO2's virtual filesystem.
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            info.EnvironmentVariables["TEMP"] = temp;
            info.EnvironmentVariables["TMP"] = temp;
            using (Process process = Process.Start(info))
            {
                var stdout = process.StandardOutput.ReadToEndAsync();
                var stderr = process.StandardError.ReadToEndAsync();
                process.WaitForExit();
                string log = stdout.Result + "\r\n" + stderr.Result;
                File.WriteAllText(Path.Combine(root, "workspace", "launcher-" + process.Id + ".log"), log);
                if (process.ExitCode != 0) MessageBox.Show(log, "LL Maker could not start", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "LL Maker", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
