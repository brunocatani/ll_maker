# LL Maker

A leveled-list editor for a Fallout 4 or Fallout 4 VR load order managed by Mod Organizer 2. Launched from MO2, it reads the selected profile's plugins, shows every weapon and leveled list with the plugins that override it, and exports the changes you make as one patch plugin.

**A personal tool.** The author will not release it on Nexus Mods, so do not expect it there: what is in this repository is all that is provided, with no packaged release and no support, and you use it at your own risk.

## What it does

- Finds weapons and leveled lists by name, editor ID, plugin or record identity.
- Edits list entries: levels, quantities, chance none and selection flags.
- Shows which plugins contribute to a list and which records use it.
- Exports `LLMaker_Distribution.esp` with only the changed lists. It never changes the source mods, MO2's activation or the load order.

[HELP.txt](HELP.txt) describes the interface, the output files, the limits and the optional MCP bridge.

## Building and running

The window is a native C++ Qt Widgets application that owns one Python parser process. The build uses the MSYS2 UCRT64 Qt 6 toolchain and an installed Python; `Build.ps1` expects MSYS2 at `C:\msys64`.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build.ps1
python -B -m unittest discover -s tests -v
```

Add `build\LLMaker.exe` to MO2 as an executable and start it from there.

## Credits

- The **Qt Project**.
- The **Mod Organizer 2 team**.

## License

[Personal Mod License](LICENSE). You may reuse its code in your own mods and tools; you may not release it or bundle it into your own mod, mod list or pack without the author's explicit permission.
