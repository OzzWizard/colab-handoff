# colab-handoff

[Türkçe](README.tr.md)

Open a GPU in the Colab web UI, hand it to your terminal, run a local command on it, get the output files back, and have the VM shut down for you. Works from Windows.

```powershell
colab-handoff run --adopt ENDPOINT --upload . --download "out/**" -- python train.py
```

> **Status: early.** One real run has passed so far, on an adopted T4 from Windows 11 (December 25, 2026): setup, a CUDA job, outputs arriving during the run, a 60 MB file and the shutdown, in 2.5 minutes. Hours-long jobs, other GPUs and `--gpu` have not been tried on real Colab. The test suite uses a simulated one.

## Why

- The official [Colab CLI](https://github.com/googlecolab/google-colab-cli) supports Linux and macOS only. This tool runs it inside WSL for you.
- GPU requests from the CLI [often fail with HTTP 503](https://github.com/googlecolab/google-colab-cli/issues/282) while the web UI hands out the same GPU. So you get the GPU in the browser, and the tool takes over from there.
- A forgotten VM burns compute units. The tool shuts it down after success, failure or Ctrl+C, and checks with the server that it is really gone. If it cannot confirm that, it says so and exits with an error.

If you want a desktop app, look at [colab-playground](https://github.com/scarletkc/colab-playground). On Linux or macOS, [mighty-colab](https://github.com/danbarua/mighty-colab) also adopts web VMs and is built for AI agents.

## Setup

You need Python 3.11+ and, on Windows, WSL 2 (`wsl --install -d Ubuntu-24.04` in an administrator PowerShell).

1. Install the official CLI. On Windows, open **Ubuntu** from the Start menu and do this there:

   ```bash
   sudo apt-get update && sudo apt-get install -y pipx
   pipx install google-colab-cli==0.8.1
   pipx inject google-colab-cli keyrings.alt
   ```

2. [Log in to Colab](#log-in-to-colab), once.

3. Install this tool from a clone of the repository, on Windows itself:

   ```powershell
   py -3 -m pip install .
   ```

4. Test the connection: `colab-handoff check`

If your default WSL distribution is not the one with the CLI, set `COLAB_HANDOFF_WSL` to its name.

### Log in to Colab

The login belongs to the official CLI, so on Windows you do it in the Ubuntu window, not in PowerShell. You need it once; later commands reuse it.

1. In Ubuntu, run `~/.local/bin/colab usage`. It prints a long Google link.
2. Open the link in any browser and choose **the Google account you use Colab with**.
3. On the consent page, **tick the Colab permission**, then approve.
4. Google shows an authorization code. Copy it, paste it into the Ubuntu window at `Enter the authorization code:` (right-click or Ctrl+Shift+V) and press Enter. Do not share this code with anyone.
5. The command now prints your compute unit balance. You are logged in.

WSL has no system keychain, so `keyrings.alt` stores the login **unencrypted** in your Ubuntu home folder. `~/.local/bin/colab logout` removes it.

If something goes wrong:

- **Permission errors (401, 403, Unauthorized):** the Colab permission was probably not ticked. Run `~/.local/bin/colab logout`, then log in again.
- **The VM you opened is not listed:** the browser notebook and the CLI may be using different Google accounts. `~/.local/bin/colab whoami` shows the CLI's account. To change it, log out and log in with the other one.
- **It asks you to log in every time:** the login could not be saved. Run `pipx inject google-colab-cli keyrings.alt` in Ubuntu and log in once more.

## Use

**With a GPU from the web UI**

1. Open an empty notebook in [Colab](https://colab.research.google.com), choose the GPU, press Connect. Keep the tab open.
2. `colab-handoff run --adopt` lists the VMs you can adopt. It never picks one by itself.
3. Run it again with the endpoint and your command. **That VM is shut down at the end**, so do not use a notebook with other work in it.

**With a new VM**, if the CLI can get one: use `--gpu T4` (or `L4`, `G4`, `A100`, `H100`, `none`) instead of `--adopt`.

| Option | Meaning |
| --- | --- |
| `--upload PATH` | File or folder to send. Repeatable. Must be inside the current folder |
| `--download GLOB` | Outputs to bring back. Repeatable. `*` stays in one folder, `**` crosses folders, a folder name means all of it |
| `--setup "COMMAND"` | Shell command to run first, such as `pip install -r requirements.txt` |
| `--time-limit MINUTES` | Stop the command after this long |
| `--stall SECONDS` | Stop it after this long without output or new files. Default 3600, `0` turns it off |
| `--min-units N` | Do not start with fewer compute units |
| `--overwrite` | Let outputs replace local files that differ |
| `--dry-run` | Only list what would be uploaded |

Everything after `--` is the command. Several words are passed on as they are; one quoted string runs in `bash`, so `-- "make && ./a.out"` works.

The exit code is that of your command. `125` means the tool itself failed, could not confirm the shutdown, or a `--download` pattern matched no file; `130` means you interrupted it.

If the terminal window was closed or the computer lost power, run `colab-handoff stop` in the same folder.

## Use it with an AI agent

Any agent that can run terminal commands, such as Claude Code or Codex, can use this tool. You open the GPU in Colab, the agent does the rest: "Run train.py on my Colab T4 and bring the checkpoints back."

[skills/colab-handoff/SKILL.md](skills/colab-handoff/SKILL.md) tells the agent how to do that safely: ask before it takes over a VM, check the upload for secrets, run long jobs in the background, and make sure the VM is off afterwards.

- **Claude Code:** copy the folder `skills/colab-handoff` to `.claude/skills/` in your project, or to `~/.claude/skills/` for all projects.
- **Other agents:** copy it to the agent's own skills folder, or tell the agent to read the file first.

These are instructions, not a technical barrier. The agent runs with the permissions you give it, and your files go to Google's machine. If an agent session breaks off during a run, run `colab-handoff check` yourself.

## What to expect

- **Files keep their paths.** `out/a.png` on Colab becomes `out/a.png` here. Finished files arrive while the command is still running, each checked with SHA-256. Files you uploaded and did not change are not sent back. Outputs in `.git`, `.venv`, `venv`, `node_modules`, `__pycache__` or behind a linked folder are not brought back either; except for `__pycache__`, the tool names such folders at the end.
- **Your local files are safe.** If an output would replace a local file that this tool did not write or upload, it goes to `.handoff/conflicts/` instead.
- **Ctrl+C keeps what has arrived**, but outputs still on the VM are lost. Use `--time-limit` for a clean stop that delivers everything.
- **There is no built-in resume.** To continue a job, upload the earlier outputs and let your command skip what exists.
- **Not uploaded from folders:** `.git`, `.venv`, `venv`, `node_modules`, `__pycache__`, and any file or folder whose name starts with `.env`. Other secrets are not detected; check with `--dry-run`. Name a `.env` file explicitly if you need it. Everything you upload goes to Google's machine.
- **If this computer disappears** during a run, the VM tries to finish the command and shut itself down about 15 minutes later. This has not been tested on real Colab, so run `colab-handoff stop` as soon as you can. Outputs that were not collected are lost.
- Large transfers are slow, because the CLI moves files in small encoded pieces. For big datasets, download them on the VM in `--setup`, into a folder that no `--download` pattern matches. Otherwise they are sent back to you.

## Limits and risks

Adoption uses internals of google-colab-cli. It was written for 0.8.1 and can break with any update. Whether Google supports it is an [open question](https://github.com/googlecolab/google-colab-cli/discussions/49). Read the [Colab FAQ](https://research.google.com/colaboratory/faq.html) for what your plan allows. This project is not affiliated with Google.

## Tests

```powershell
py -3 tests/run_parallel.py
```

They use a fake `colab` command: no account, network or compute units needed. A few tests need `bash` or Linux signals and are skipped on Windows.

## License

[MIT](LICENSE)
