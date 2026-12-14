#!/usr/bin/env python3
"""Inspect index blobs only. Never print paths, matched content or Git errors.

## 커밋 전 비밀값 검사

스테이징 후 저장소 루트에서 `python3 scripts/check-staged-secrets.py`를 실행한다.
로컬에서 자동 검사하려면 기존 pre-commit 훅에 위 명령을 추가하고 실패 시 커밋을 중단하도록 설정한다.
검사기는 Git 인덱스에 추가하거나 수정한 파일에서 환경 파일, 개인키, 일부 공급자 토큰과 자격 증명 리터럴을 찾고 탐지 유형만 출력한다.
실제 운영값은 비공개 인벤토리에서 관리한다. 패턴 검사로 모든 비밀값이나 개인정보를 식별할 수 없으므로 공개 전 변경 내용도 직접 검토한다.
"""
import os
import re
import subprocess
import sys

PRIVATE_PATH = re.compile(
    rb"(?:^|/)(?:\.env(?:\..*)?|.*\.env|.*\.(?:key|p12|pfx)|"
    rb".*\.tfstate(?:\..*)?|id_(?:rsa|ecdsa|ed25519))$", re.I
)
RULES = {
    "private key": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "provider token": rb"\b(?:gh[pousr]_[A-Za-z0-9]{35,}|github_pat_[\w]{50,}|"
                      rb"AKIA[A-Z0-9]{16}|AIza[\w-]{35}|xox[baprs]-[\w-]{20,})\b",
    "literal credential": rb"""(?im)^\s*(?:export\s+)?["']?(?:[\w-]+_)?(?:password|api_key|access_token|client_secret|secret_key)["']?\s*[:=]\s*["']?[\w+/=-]{16,}""",
}


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        stderr=subprocess.DEVNULL,
    )


def main():
    # Use the staged object IDs directly, even for unusual names or symlinks.
    records = git(
        "diff", "--cached", "--raw", "--no-abbrev", "--no-renames",
        "--no-ext-diff", "--no-textconv", "--diff-filter=ACMRTU", "-z",
    ).split(b"\0")
    findings = set()
    for header, path in zip(records[::2], records[1::2]):
        _, mode, _, oid, status = header.split()
        if status == b"U":
            findings.add("unmerged entry")
            continue
        if mode == b"160000":  # A submodule points to a commit, not a file.
            continue
        if PRIVATE_PATH.search(path) and path.split(b"/")[-1] != b".env.example":
            findings.add("sensitive file type")
            continue
        data = git("cat-file", "blob", oid)
        for label, pattern in RULES.items():
            if re.search(pattern, data):
                findings.add(label)
    if findings:
        print("Commit blocked. Review staged changes (" + ", ".join(sorted(findings)) + ").",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError):
        sys.exit("Could not inspect the Git index.")
