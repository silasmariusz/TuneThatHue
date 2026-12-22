#!/bin/sh
##
##   ███████ ██   ██ ▄█████▄ ▄██████ ███████ ██   ██ ▄█████▄ ███████ ██   ██ ██   ██ ▄██████
##     ▐█▌   ██   ██ ██   ██ ██▄▄▄▄    ▐█▌   ██▄▄▄██ ██▄▄▄██   ▐█▌   ██▄▄▄██ ██   ██ ██▄▄▄▄
##     ▐█▌   ██   ██ ██   ██ ██▀▀▀▀    ▐█▌   ██▀▀▀██ ██▀▀▀██   ▐█▌   ██▀▀▀██ ██   ██ ██▀▀▀▀
##     ▐█▌   ▀█████▀ ██   ██ ▀██████   ▐█▌   ██   ██ ██   ██   ▐█▌   ██   ██ ▀█████▀ ▀██████
##
##   Copyright © 2008-2027, Silas Mariusz <silas@qnap.com.antispam>
##                          QNAP Club Polska
##
##   www.qnaputilities.com  forum.qnap.net.pl
##
##   LICENSE: Freeware
##
##   ┌─────────┬───────────────────────────────────────────────┐
##   │ File    │ qnap/update-feed.sh                           │
##   ├─────────┼───────────────────────────────────────────────┤
##   │ Package │ TuneThatHue, QPKG TuneThatHue                 │
##   ├─────────┼───────────────────────────────────────────────┤
##   │ Runs on │ the machine that publishes (Linux, curl, FTP) │
##   └─────────┴───────────────────────────────────────────────┘
##
# TuneThatHue's update feed, tunethathue/latest.json on pub (pub.nasutils.net and pub.qnaputilities.com serve the same
# folder; D3, FEEDS in python/update_check.py). The QNAP package reads it once every 14 days; until the file exists the
# page never says that a new version is out. Without --upload it only checks and prints the file it would write.
#
#   qnap/update-feed.sh            check, print latest.json
#   qnap/update-feed.sh --upload   check, upload, read back
#
# The release is the one the App Center feed lists (https://www.qnaputilities.com/repo.xml, item TuneThatHue): the page
# must not announce a package App Center does not offer yet. Run it last in a release (README-BUILD.md). The notes are
# the version's bullets in CHANGELOG.md, without the decision numbers.
#
# Checks, each stops the run: the package downloads from pub.nasutils.net/tunethathue/download/ (its SHA-256 is worked
# out from the download), CHANGELOG.md has the version, and the JSON passes the daemon's own rules (read_feed).
# Needs: the FTP account of the site (/_dev.rtorrent16/.local/demo-ftp.env: DEMO_FTP_HOST, DEMO_FTP_USER,
# DEMO_FTP_PASS; FTP_ENV overrides the path), curl, python3 3.11 or newer.
# Undo: upload the previous file, or delete tunethathue/latest.json by FTP; a NAS keeps its last answer until its next
# question, up to 14 days later.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
FTP_ENV="${FTP_ENV:-/_dev.rtorrent16/.local/demo-ftp.env}"
FEED_PATH="tunethathue/latest.json"

die() {
	echo "update-feed: $*" >&2
	exit 1
}

TMP=$(mktemp -d)
trap 'rm -rf "${TMP:?}"' EXIT

curl -fsSL -o "$TMP/repo.xml" https://www.qnaputilities.com/repo.xml || die "repo.xml does not download"
VERSION=$(
	python3 - "$TMP/repo.xml" <<'PY'
import sys, xml.etree.ElementTree as E
for item in E.parse(sys.argv[1]).getroot().iter("item"):
    if item.findtext("internalName") == "TuneThatHue":
        print(item.findtext("version"))
        break
PY
)
[ -n "$VERSION" ] || die "repo.xml lists no TuneThatHue"
URL="https://pub.nasutils.net/tunethathue/download/TuneThatHue_${VERSION}.qpkg" # the page's "Download the package"
curl -fsS -o "$TMP/package" "$URL" || die "$URL does not download"
SHA=$(sha256sum "$TMP/package" | cut -d' ' -f1)

VERSION="$VERSION" URL="$URL" SHA="$SHA" ROOT="$ROOT" python3 - "$TMP/latest.json" <<'PY'
import json, os, re, sys
root, version = os.environ["ROOT"], os.environ["VERSION"]
sys.path.insert(0, root + "/python")
sys.dont_write_bytecode = True
import update_check
changes = open(root + "/CHANGELOG.md", encoding="utf-8").read()
m = re.search(r"^## %s \(.*?\)\n(.*?)(?=^## |^Details: |\Z)" % re.escape(version), changes, re.M | re.S)
if not m:
    sys.exit("update-feed: CHANGELOG.md has no " + version)
notes = re.sub(r"\n +", " ", m.group(1).strip())  # a bullet is one line
notes = re.sub(r" \(D\d+(, D\d+)*\)", "", notes).replace("**", "").replace("`", "")
feed = {"version": version, "url": os.environ["URL"], "sha256": os.environ["SHA"], "notes": notes}
data = json.dumps(feed, indent=2, ensure_ascii=False) + "\n"
if update_check.read_feed(feed) is None or len(data.encode()) >= update_check.MAX_BYTES:
    sys.exit("update-feed: the daemon would not accept this feed")
open(sys.argv[1], "w", encoding="utf-8").write(data)
PY
cat "$TMP/latest.json"
[ "${1:-}" = --upload ] || {
	echo "(not uploaded; --upload writes it to pub.qnaputilities.com/$FEED_PATH)"
	exit 0
}

# shellcheck disable=SC1090
. "$FTP_ENV"
curl -sS -m 120 --ftp-create-dirs -u "$DEMO_FTP_USER:$DEMO_FTP_PASS" -T "$TMP/latest.json" \
	"ftp://$DEMO_FTP_HOST/pub.qnaputilities.com/$FEED_PATH"
# both hosts serve the folder; the daemon reads the first and falls back to the second
for host in pub.nasutils.net pub.qnaputilities.com; do
	curl -fsS -o "$TMP/back" "https://$host/$FEED_PATH?nc=$(date +%s)" || die "$host does not give the feed back"
	cmp -s "$TMP/back" "$TMP/latest.json" || die "the read-back from $host differs from what was uploaded"
	echo "update-feed: https://$host/$FEED_PATH names $VERSION"
done
