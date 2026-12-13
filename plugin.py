"""Song source for the UltraStar Deluxe open song catalog."""

import json
import threading
from collections import defaultdict
from pathlib import Path
from time import monotonic
from urllib.parse import quote
from urllib.request import urlopen

from rpc import SourceError, copy_stream, request, serve

TREE_URL = (
    "https://api.github.com/repos/UltraStar-Deluxe/songs/git/trees/HEAD?recursive=1"
)
RAW_URL = "https://raw.githubusercontent.com/UltraStar-Deluxe/songs"
METADATA = json.loads(
    Path(__file__).with_name("metadata.json").read_text(encoding="utf-8")
)
CHARTS = {"song.txt": None, "duet.txt": "Duet", "instrumental.txt": "Instrumental"}
MEDIA_NAMES = {
    "audio",
    "song",
    "instrumental",
    "vocals",
    "cover",
    "background",
    "video",
}
MEDIA_TYPES = {
    ".mp3",
    ".ogg",
    ".wav",
    ".flac",
    ".m4a",
    ".webm",
    ".mp4",
    ".png",
    ".jpg",
    ".jpeg",
}


def make_catalog(tree):
    groups = defaultdict(dict)
    for entry in tree["tree"]:
        parts = entry["path"].split("/")
        if (
            entry["mode"] == "100644"
            and len(parts) == 3
            and parts[0] == "Creative Commons"
        ):
            groups["/".join(parts[:2])][parts[2]] = entry.get("sha")

    revision = tree["sha"]
    catalog = {}
    for folder, files in sorted(groups.items(), key=lambda item: item[0].casefold()):
        artist, separator, title = folder.rsplit("/", 1)[1].partition(" - ")
        if not separator or "license.txt" not in files:
            continue
        url = f"{RAW_URL}/{revision}/{quote(folder)}"
        media = sorted(
            name
            for name in files
            if Path(name).stem in MEDIA_NAMES and Path(name).suffix in MEDIA_TYPES
        )
        cover = next((name for name in media if Path(name).stem == "cover"), None)
        for chart, edition in CHARTS.items():
            if chart not in files:
                continue
            audio_stems = (
                ("instrumental",) if chart == "instrumental.txt" else ("audio", "song")
            )
            audio = next(
                (name for name in media if Path(name).stem in audio_stems), None
            )
            if not audio:
                continue
            result_id = f"{folder}/{chart}"
            result = {
                "id": result_id,
                "artist": artist,
                "title": title,
                "duet": chart == "duet.txt",
                "hasVideo": any(Path(name).stem == "video" for name in media),
                "preview": f"{url}/{quote(audio)}",
                **METADATA.get(files[chart], {}),
            }
            if cover:
                result["cover"] = f"{url}/{quote(cover)}"
            if edition:
                result["edition"] = edition
            catalog[result_id] = (result, url, chart, ["license.txt", *media])
    return catalog


class OpenSongs:
    def __init__(self):
        self.lock = threading.Lock()
        self.catalog = {}
        self.refresh_after = 0

    def configure(self, _options):
        return {"ready": True}

    def songs(self):
        with self.lock:
            if monotonic() >= self.refresh_after:
                with urlopen(request(TREE_URL), timeout=10) as response:
                    tree = json.load(response)
                if tree.get("truncated"):
                    raise SourceError("The Open Songs catalog is incomplete.")
                self.catalog = make_catalog(tree)
                self.refresh_after = monotonic() + 600
            return self.catalog

    def search(self, params, check_cancelled):
        query = (params.get("query") or "").casefold().strip()
        words = [] if query == "open songs" else query.split()
        start = max(0, int(params.get("cursor") or 0))
        limit = max(1, min(int(params["limit"]), 100))
        matches = {}
        for result_id, (result, *_) in self.songs().items():
            check_cancelled()
            haystack = f"{result['artist']} {result['title']}".casefold()
            if all(word in haystack for word in words):
                folder = result_id.rsplit("/", 1)[0]
                matches.setdefault(folder, []).append(result)
        tracks = list(matches.values())
        if params.get("sort") == "newest":
            tracks.sort(
                key=lambda variants: variants[0].get("addedAt", ""), reverse=True
            )
        end = start + limit
        page = {
            "results": [
                result for variants in tracks[start:end] for result in variants
            ],
            "total": len(matches),
        }
        if end < len(matches):
            page["nextCursor"] = str(end)
        return page

    def download(self, params, check_cancelled, progress):
        song = self.songs().get(params["resultId"])
        if song is None:
            raise SourceError("This song is no longer in Open Songs.")
        _, url, chart, media = song
        destination = Path(params["stagingDir"])
        files = [chart, *media]
        for index, name in enumerate(files):
            progress("files", "Downloading song files", index / len(files))
            with urlopen(request(f"{url}/{quote(name)}"), timeout=15) as response:
                size = int(response.headers.get("Content-Length") or 0)

                def report(transferred):
                    fraction = min(transferred / size, 1) if size else 0
                    progress(
                        "files",
                        "Downloading song files",
                        (index + fraction) / len(files),
                    )

                # Encore scans every .txt file in a song folder as a chart.
                filename = "LICENSE" if name == "license.txt" else name
                copy_stream(response, destination / filename, check_cancelled, report)
        progress("files", "Downloading song files", 1)
        return {"notes": chart}


if __name__ == "__main__":
    serve(OpenSongs())
