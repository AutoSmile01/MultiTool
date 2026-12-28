using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

static class Program
{
    private static string QuoteArg(string arg)
    {
        if (string.IsNullOrEmpty(arg))
            return "\"\"";
        if (arg.IndexOfAny(new[] { ' ', '\t', '"', '\n', '\v' }) == -1)
            return arg;

        // Standard Windows CommandLineToArgvW escaping for backslashes and quotes
        var sb = new StringBuilder();
        sb.Append('"');
        int bsCount = 0;
        foreach (char c in arg)
        {
            if (c == '\\')
            {
                bsCount++;
            }
            else if (c == '"')
            {
                sb.Append('\\', bsCount * 2 + 1);
                sb.Append('"');
                bsCount = 0;
            }
            else
            {
                if (bsCount > 0)
                {
                    sb.Append('\\', bsCount);
                    bsCount = 0;
                }
                sb.Append(c);
            }
        }
        if (bsCount > 0)
            sb.Append('\\', bsCount * 2);
        sb.Append('"');
        return sb.ToString();
    }

    [STAThread]
    static void Main(string[] args)
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string pythonw = Path.Combine(baseDir, ".venv", "Scripts", "pythonw.exe");
        if (!File.Exists(pythonw))
        {
            MessageBox.Show(
                "Не найдено окружение .venv. Запусти install.bat (или uv sync) в папке проекта.",
                "MultiTool",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning
            );
            return;
        }

        var argList = new List<string> { "-m", "app.main" };
        if (args != null)
        {
            foreach (var a in args)
            {
                if (!string.IsNullOrWhiteSpace(a))
                    argList.Add(QuoteArg(a));
            }
        }

        var psi = new ProcessStartInfo
        {
            FileName = pythonw,
            Arguments = string.Join(" ", argList),
            WorkingDirectory = baseDir,
            UseShellExecute = false,
            CreateNoWindow = true
        };

        try
        {
            Process.Start(psi);
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "Не удалось запустить MultiTool:\n" + ex.Message,
                "MultiTool",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
        }
    }
}
