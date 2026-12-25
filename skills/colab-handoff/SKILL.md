---
name: colab-handoff
description: Run a command on a Google Colab GPU from this computer, including Windows, and bring the output files back. Use when the user wants to train, render, transcode or compute on Colab, needs a GPU this computer lacks, or has a Colab VM open that should run a local project. Not for editing notebooks.
---

# colab-handoff

The tool uploads files to a Colab VM, runs one command there, downloads the outputs and shuts the VM down. A running VM uses the user's paid compute units, so the rules about stopping matter most.

## Before the run

1. Run `colab-handoff check`. If it fails, show the user the setup section of the README. The Google login is theirs to do.
2. Get a VM. Ask the user to open an **empty** notebook in Colab, pick the GPU, press Connect and keep the tab open. Requests through `--gpu` often fail with HTTP 503.
3. Run `check` again. It lists VMs that can be adopted, with hardware and endpoint.
   - Tell the user which VM you will use and that **it is shut down at the end**, which ends anything else running in that notebook. Get their yes, unless they already told you to use it.
   - More than one VM, or not the hardware they asked for: ask. Do not guess.
4. Go to the project folder. All paths are relative to it.
5. Add `--dry-run` to the command and read the file list. Everything on it goes to Google's machine. Look for keys, tokens, customer data and needless large files. Only names starting with `.env` and common tool folders are left out automatically.

## The run

```
colab-handoff run --adopt ENDPOINT --upload src --upload data --upload requirements.txt --download "out/**" --setup "pip install -r requirements.txt" --time-limit 120 -- python src/train.py
```

- **Start it as a background task** if it may outlast your tool's time limit. If your tool kills it, it cannot shut the VM down.
- Always set `--time-limit` (minutes) to a sensible maximum. It stops the command and still delivers the outputs.
- Quote `--download` patterns. Name everything the user needs: whatever matches no pattern is lost with the VM. `*` stays in one folder, `**` crosses folders.
- Upload every file the command and `--setup` need, including `requirements.txt`.
- Make the command write its results to files inside the project folder, and save checkpoints during long jobs. Finished files arrive while it runs.
- Colab runs Linux. Use forward slashes and `python`, not `py`. For `&&`, pipes or variables, pass one quoted string after `--`; it runs in `bash`.
- If the command prints nothing for an hour, it is stopped. Raise `--stall` (seconds) for long silent jobs.
- For the first run of a new job, try a small version. A missing package then costs minutes, not hours.
- One run per folder at a time.

## After the run

| Exit code | Meaning | Do |
| --- | --- | --- |
| 0 | Command succeeded, outputs are here, VM confirmed off | Check the output files, then report |
| 125 | The tool failed, a `--download` pattern matched nothing, or the shutdown is not confirmed | Read the lines marked `!!!`, then run `colab-handoff check` |
| 130 | Interrupted | Run `colab-handoff check` |
| other | Exit code of the command itself | Read `.handoff/job.log` |

- Files listed under `.handoff/conflicts/` were not put in place, because a different local file exists. Show them to the user. Use `--overwrite` only if they agree.
- The VM is gone after every run. For another attempt, the user has to open a new one.

## Aborting, or when the tool was killed

1. End the `colab-handoff` process if it is still running.
2. Run `colab-handoff stop` in the same project folder. It shuts down only the VM of that folder.
3. Run `colab-handoff check`. If a VM is still listed that you started or adopted, tell the user at once.

Never stop a VM that this work did not adopt or start. Use `stop --endpoint` or `stop --forget` only after the user has said whose VM it is.
