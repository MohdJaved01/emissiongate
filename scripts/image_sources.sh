#!/usr/bin/env bash
# Collect the source code of the copyleft parts of an image, for the source image pushed beside it
# (ADR-0035): every Debian package at its exact version, OpenTofu and the AWS provider.
#
#   scripts/image_sources.sh IMAGE EMPTY_DIR
#
# Needs Docker and network. A version that Debian no longer lists comes from snapshot.debian.org.
set -euo pipefail
image="${1:?usage: $0 IMAGE EMPTY_DIR}"
out="$(realpath -e "${2:?usage: $0 IMAGE EMPTY_DIR}")"
root="$(cd "$(dirname "$0")/.." && pwd)"
[ -z "$(ls -A "$out")" ] || { echo "$out is not empty" >&2; exit 1; }

docker run --rm --user 0 -v "$out:/out" --entrypoint bash "$image" -euc '
  mkdir /out/debian && cd /out/debian
  dpkg-query -W -f "\${source:Package} \${source:Version}\n" | sort -u > /out/debian-packages.txt
  sed -i "s/^Types: deb$/Types: deb deb-src/" /etc/apt/sources.list.d/debian.sources
  apt-get update -qq
  while read -r name version; do
    apt-get source -qq --download-only -o APT::Sandbox::User=root "$name=$version" > /dev/null 2>&1 \
      || echo "$name $version"
  done < /out/debian-packages.txt > /tmp/missing
  python -I - /tmp/missing <<"PY"
import hashlib, json, sys, time, urllib.parse, urllib.request

def get(url):
    for wait in (2, 10, 30, 0):
        try:
            with urllib.request.urlopen("https://snapshot.debian.org" + url, timeout=60) as r:
                return r.read()
        except OSError as exc:
            if not wait:
                raise SystemExit(f"{url}: {exc}")
            time.sleep(wait)

for line in open(sys.argv[1]):
    name, version = line.split()
    path = f"/mr/package/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/srcfiles"
    for entry in json.loads(get(path))["result"]:
        sha1 = entry["hash"]
        file = json.loads(get(f"/mr/file/{sha1}/info"))["result"][0]["name"]
        data = get(f"/file/{sha1}")
        assert hashlib.sha1(data).hexdigest() == sha1 and "/" not in file, file
        open(file, "wb").write(data)
    print("from snapshot.debian.org:", name, version)
PY
  while read -r name version; do
    ls "${name}_${version#*:}.dsc" > /dev/null || { echo "no source for $name $version" >&2; exit 1; }
  done < /out/debian-packages.txt
  chown -R "$(stat -c %u:%g /out)" /out
'
grep -oE 'https://github\.com/opentofu/[a-z-]+/releases/download/v[0-9.]+' "$root/Dockerfile" | sort -u \
  | while read -r url; do
      repo="$(cut -d/ -f5 <<< "$url")" tag="${url##*/}"
      curl -sSfL --retry 3 -o "$out/$repo-$tag.tar.gz" \
        "https://github.com/opentofu/$repo/archive/refs/tags/$tag.tar.gz"
    done
[ "$(find "$out" -maxdepth 1 -name '*.tar.gz' | wc -l)" = 2 ] || { echo "OpenTofu sources missing" >&2; exit 1; }
cp "$root/THIRD_PARTY.md" "$out/"
echo "$(wc -l < "$out/debian-packages.txt") Debian source packages, $(du -sh "$out" | cut -f1)"
