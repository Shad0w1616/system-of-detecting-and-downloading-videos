"""Check source syntax, configuration formats, and common secret signatures."""
import ast
import json
from pathlib import Path
import re
import subprocess

import yaml


ROOT = Path(__file__).resolve().parents[1]
SECRET_PATTERNS = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"),
    "AWS access key ID": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "GitLab token": re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"),
    "Vault payload": re.compile(r"(?m)^\$ANSIBLE_VAULT;[0-9.]"),
    "URL with embedded credentials": re.compile(r"https?://[^\s/@:]+:[^\s/@]+@[^\s/]+"),
}


# Exact fixture values used to verify that URL authentication is rejected.
CREDENTIAL_URL_FIXTURES = {
    ("agent/test_transport.py", "https://" "user:password@example.org"),
    ("agent/test_url_policy.py", "https://" "user:secret@example.org"),
}


def validate():
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
    ).decode("utf-8").split("\0")
    count = 0
    findings = []
    for name in sorted(set(filter(None, names))):
        path = ROOT / name
        if not path.is_file() or path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico"}:
            continue
        if path.name.startswith(".env") and path.name != ".env.example":
            findings.append(f"{name}: environment file")
            continue
        try:
            content = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            findings.append(f"{name}: unexpected binary file")
            continue
        if path.suffix == ".py":
            ast.parse(content, filename=name)
        elif path.suffix in {".yml", ".yaml"} or name.endswith((".yml.reference.txt", ".yaml.reference.txt")):
            list(yaml.load_all(content, Loader=yaml.BaseLoader))
        elif path.suffix == ".json":
            json.loads(content)
        for label, pattern in SECRET_PATTERNS.items():
            for match in pattern.finditer(content):
                if label == "URL with embedded credentials" and (
                    name, match.group()
                ) in CREDENTIAL_URL_FIXTURES:
                    continue
                line = content.count("\n", 0, match.start()) + 1
                findings.append(f"{name}:{line}: {label}")
        count += 1
    if findings:
        raise SystemExit("\n".join(findings))
    print(f"Checked {count} text files.")


if __name__ == "__main__":
    validate()
