#!/usr/bin/env python3
"""Helpers for scripts/start_all.sh. Never prints secret values.

  export-env FILE...     print shell `export` lines for the dotenv files (eval'd by
                         start_all.sh; stdout is never logged)
  check-env NAME...      report set/missing per variable name (values never shown)
  redact                 copy stdin to stdout, replacing secret values from the environment
  audio-devices          print "<mic_index> <speaker_index>" (ReSpeaker in, HDMI/DP out; '-' if none)
"""
import os
import re
import shlex
import sys

SECRET_NAME = re.compile(r"TOKEN|SECRET|API_KEY|PASSWORD|AUTH_KEY|_KEY$")


def parse_dotenv(path):
    values = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
            if not match or line.lstrip().startswith("#"):
                continue
            value = match.group(2)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            else:
                value = re.sub(r"\s+#.*$", "", value)
            values[match.group(1)] = value
    return values


def export_env(paths):
    for path in paths:
        if os.path.isfile(path):
            for name, value in parse_dotenv(path).items():
                print(f"export {name}={shlex.quote(value)}")


def check_env(names):
    missing = 0
    for name in names:
        present = bool(os.environ.get(name, "").strip())
        missing += not present
        print(f"  {name}: {'set' if present else 'MISSING'}")
    return 1 if missing else 0


def redact():
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # exit on EOF only, after the service
    secrets = sorted({v for k, v in os.environ.items() if SECRET_NAME.search(k.upper()) and v and len(v) >= 6},
                     key=len, reverse=True)
    generic = re.compile(r"(?i)\b(token|api_key|api-key|access_token)=([^\s&\"']+)")
    for line in sys.stdin:
        for value in secrets:
            line = line.replace(value, "[REDACTED]")
        line = generic.sub(r"\1=[REDACTED]", line)
        line = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}", "[REDACTED]", line)
        sys.stdout.write(line)
        sys.stdout.flush()


def audio_devices():
    try:
        import sounddevice as sd
        devices = list(sd.query_devices())
    except Exception:
        print("- -")
        return
    mic = next((i for i, d in enumerate(devices)
                if d["max_input_channels"] >= 2 and re.search(r"respeaker|C48K2Ch", d["name"], re.I)), "-")
    # The legacy UDP AudioPlayer keeps an output stream open; park it on HDMI/DP so the
    # Melo board playback can open the ReSpeaker exclusively via aplay.
    speaker = next((i for i, d in enumerate(devices)
                    if d["max_output_channels"] > 0 and re.search(r"i2s.*-dp|hdmi", d["name"], re.I)), "-")
    print(f"{mic} {speaker}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    command, args = sys.argv[1], sys.argv[2:]
    if command == "export-env":
        export_env(args)
    elif command == "check-env":
        return check_env(args)
    elif command == "redact":
        redact()
    elif command == "audio-devices":
        audio_devices()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
