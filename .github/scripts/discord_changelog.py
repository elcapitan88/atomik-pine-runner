#!/usr/bin/env python3
"""Post member-facing release notes to the Atomik Discord #changelog channel.

Runs after a production deploy succeeds. It posts every merged pull request that
  - has the `changelog` label,
  - does not have the `changelog-posted` label yet, and
  - is contained in the deployed commit,
using ONLY the "## Changelog" section of the PR description (never the title,
commits, diff or anything else). Each posted PR then gets `changelog-posted`, so a
re-run or a later deploy never posts it twice.

No label = nothing posted. Account fixes, data repairs, security fixes and internal
work never get the label. Remove the label before the deploy to stop a post.

Environment:
  GH_TOKEN          token that can read the repo and label PRs
  REPO              owner/name
  DEPLOYED_SHA      the commit now live in production
  DISCORD_WEBHOOK   the #changelog channel webhook (repo secret DISCORD_CHANGELOG_WEBHOOK)
  DRY_RUN=1         print the Discord payload instead of posting and labeling
"""
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
LABEL = "changelog"
POSTED = "changelog-posted"
COLOR = 0x00C6E0  # Atomik cyan
MAX_EMBEDS = 10  # Discord: per message
MAX_MESSAGE_CHARS = 5800  # Discord: 6000 across all embeds of a message
MAX_DESCRIPTION = 4000  # Discord: 4096 per embed description

SECTION = re.compile(r"^#{2,3}[ \t]*changelog[ \t]*$(.*?)(?=^#{1,3}[ \t]|\Z)", re.I | re.M | re.S)
EMPTY_NOTES = {"", "none", "n/a", "na", "skip", "-"}
# Tool attribution that ends PR descriptions ("🤖 Generated with [Claude Code](…)",
# "Co-Authored-By: …"). The Changelog section is usually last, so these lines fell
# inside it and were posted to members; they are never part of the note.
ATTRIBUTION = re.compile(
    r"^[ \t]*(?:[^\w\s]+[ \t]*)?(?:generated (?:with|by)[ \t]+\[?claude code\b.*|co-authored-by:.*)$\n?",
    re.I | re.M,
)
TRAILING_RULE = re.compile(r"(?:\n[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*)+\Z")


def gh(method, path, body=None):
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "atomik-changelog",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def note_from_body(body):
    """The member-facing note: the PR description's '## Changelog' section, or ''."""
    # Bodies edited on Windows carry "\r\n" and stray "\r" ("\r\r\r\n"). "$" never matches before a
    # "\r", so a real note was skipped as "no note": normalise every line ending first.
    m = SECTION.search(re.sub(r"\r+\n|\r", "\n", body or ""))
    if not m:
        return ""
    text = re.sub(r"<!--.*?-->", "", m.group(1), flags=re.S)
    text = TRAILING_RULE.sub("", ATTRIBUTION.sub("", text).rstrip()).strip()
    return "" if text.lower().strip(" .") in EMPTY_NOTES else text


def labeled_unposted_prs(repo):
    """Merged PRs with `changelog` and without `changelog-posted`, oldest merge first."""
    found, page = [], 1
    while True:
        items = gh("GET", f"/repos/{repo}/issues?labels={LABEL}&state=closed&per_page=100&page={page}")
        for it in items:
            pr = it.get("pull_request") or {}
            names = {l["name"] for l in it.get("labels", [])}
            if pr.get("merged_at") and POSTED not in names:
                found.append(it)
        if len(items) < 100:
            break
        page += 1
    return sorted(found, key=lambda it: it["pull_request"]["merged_at"])


def is_deployed(repo, merge_sha, deployed_sha):
    """True when merge_sha is the deployed commit or one of its ancestors."""
    cmp = gh("GET", f"/repos/{repo}/compare/{merge_sha}...{deployed_sha}")
    return cmp.get("status") in ("ahead", "identical")


def today():
    try:
        from zoneinfo import ZoneInfo

        d = datetime.datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        d = datetime.datetime.now(datetime.timezone.utc)
    return f"{d:%b} {d.day}, {d.year}"


def messages(notes):
    """Group notes into Discord messages (one embed per note, within Discord's limits)."""
    header = f"**Atomik update · {today()}**"
    out, embeds, size = [], [], 0
    for note in notes:
        text = note if len(note) <= MAX_DESCRIPTION else note[: MAX_DESCRIPTION - 1] + "…"
        if embeds and (len(embeds) == MAX_EMBEDS or size + len(text) > MAX_MESSAGE_CHARS):
            out.append(embeds)
            embeds, size = [], 0
        embeds.append({"description": text, "color": COLOR})
        size += len(text)
    if embeds:
        out.append(embeds)
    return [
        {
            "username": "Atomik Changelog",
            "content": header if i == 0 else None,
            "embeds": e,
            "allowed_mentions": {"parse": []},  # a note can never ping @everyone or anyone
        }
        for i, e in enumerate(out)
    ]


def post(webhook, payload):
    url = webhook + ("&" if "?" in webhook else "?") + "wait=true"
    payload = {k: v for k, v in payload.items() if v is not None}
    req = urllib.request.Request(
        url,
        method="POST",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "atomik-changelog"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


def main():
    repo, sha = os.environ["REPO"], os.environ["DEPLOYED_SHA"]
    dry = os.environ.get("DRY_RUN") == "1"
    webhook = os.environ.get("DISCORD_WEBHOOK", "")
    if not webhook and not dry:
        print("::warning::DISCORD_CHANGELOG_WEBHOOK secret is not set; nothing posted")
        return 0

    ready = []  # (number, note)
    for it in labeled_unposted_prs(repo):
        n = it["number"]
        pr = gh("GET", f"/repos/{repo}/pulls/{n}")
        if not pr.get("merge_commit_sha") or not is_deployed(repo, pr["merge_commit_sha"], sha):
            print(f"#{n}: not in {sha[:8]} yet, skipped")
            continue
        note = note_from_body(pr.get("body"))
        if not note:
            print(f"::warning::#{n} has the '{LABEL}' label but no '## Changelog' note; not posted")
            continue
        ready.append((n, note))

    if not ready:
        print(f"Nothing to post for {repo} @ {sha[:8]}")
        return 0

    for payload in messages([note for _, note in ready]):
        if dry:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            post(webhook, payload)
    for n, _ in ready:
        if not dry:
            gh("POST", f"/repos/{repo}/issues/{n}/labels", {"labels": [POSTED]})
        print(f"#{n}: posted")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.HTTPError as e:
        print(f"::error::{e.code} {e.reason} on {e.url.split('?')[0].split('/webhooks/')[0]}")
        sys.exit(1)
