"""Klient i vogël për ACRCloud File Scanning API.

Një kontejner "File Scanning" me motorët Audio Fingerprint + AI Music Detection
kthen në një përgjigje të vetme si identifikimin e këngës (copyright) ashtu
edhe vlerësimin AI / njeri.

Dokumentacioni: https://docs.acrcloud.com/reference/console-api/file-scanning/file-scanning
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

REGIONS = {
    "Evropë (eu-west-1)": "eu-west-1",
    "SHBA (us-west-2)": "us-west-2",
    "Azi (ap-southeast-1)": "ap-southeast-1",
}

STATE_TEXT = {
    0: "Në përpunim",
    1: "Gati",
    -1: "Pa rezultate",
    -2: "Audio e pavlefshme",
    -3: "Gabim gjatë shkarkimit",
}

AI_THRESHOLD = 50.0  # ACRCloud: ai_probability >= 50% => ai_generated


class ACRError(Exception):
    pass


# ---------------------------------------------------------------- HTTP

class ACRClient:
    def __init__(self, token: str, container_id: str, region: str = "eu-west-1",
                 base_url: Optional[str] = None, timeout: int = 60):
        if not token or not container_id:
            raise ACRError("Mungon tokeni ose ID e kontejnerit.")
        self.token = token.strip()
        self.container_id = str(container_id).strip()
        self.base = (base_url or f"https://api-{region}.acrcloud.com").rstrip("/")
        self.timeout = timeout

    @property
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def _url(self, path: str) -> str:
        return f"{self.base}/api/fs-containers/{self.container_id}{path}"

    def _check(self, r) -> Any:
        if r.status_code == 401:
            raise ACRError("Tokeni nuk pranohet (401). Kontrollo tokenin.")
        if r.status_code == 403:
            raise ACRError("S'ke leje për këtë kontejner (403).")
        if r.status_code == 404:
            raise ACRError("Kontejneri ose skedari nuk u gjet (404). Kontrollo ID-në dhe rajonin.")
        if r.status_code == 429:
            raise ACRError("Shumë kërkesa njëherësh (429). Prit pak dhe provo sërish.")
        if r.status_code >= 400:
            raise ACRError(f"Gabim nga ACRCloud ({r.status_code}): {r.text[:300]}")
        if r.status_code == 204 or not r.content:
            return {}
        try:
            return r.json()
        except ValueError:
            raise ACRError(f"Përgjigje e papritur: {r.text[:300]}")

    def upload(self, data: bytes, filename: str) -> str:
        import requests
        r = requests.post(
            self._url("/files"),
            headers=self._headers,
            data={"data_type": "audio", "name": filename},
            files={"file": (filename, data)},
            timeout=max(self.timeout, 180),
        )
        body = self._check(r)
        obj = body.get("data", body) if isinstance(body, dict) else body
        if isinstance(obj, list):
            obj = obj[0] if obj else {}
        fid = obj.get("id") if isinstance(obj, dict) else None
        if not fid:
            raise ACRError(f"Ngarkimi u krye, por s'u kthye ID: {str(body)[:300]}")
        return str(fid)

    def get_file(self, file_id: str) -> dict:
        import requests
        r = requests.get(self._url(f"/files/{file_id}"), headers=self._headers,
                         timeout=self.timeout)
        body = self._check(r)
        obj = body.get("data", body) if isinstance(body, dict) else body
        if isinstance(obj, list):
            obj = obj[0] if obj else {}
        return obj or {}

    def delete(self, file_id: str) -> None:
        import requests
        r = requests.delete(self._url(f"/files/{file_id}"), headers=self._headers,
                            timeout=self.timeout)
        self._check(r)

    def wait(self, file_id: str, max_seconds: int = 300, every: float = 4.0,
             on_tick: Optional[Callable[[float], None]] = None) -> dict:
        start = time.time()
        while True:
            obj = self.get_file(file_id)
            if _int(obj.get("state"), 0) != 0:
                return obj
            elapsed = time.time() - start
            if elapsed > max_seconds:
                raise ACRError("Analiza po zgjat shumë. Provo përsëri më vonë "
                               "(skedari mbetet në kontejner).")
            if on_tick:
                on_tick(elapsed)
            time.sleep(every)


# ---------------------------------------------------------------- parsing

@dataclass
class Track:
    title: str
    artists: str
    album: str = ""
    label: str = ""
    release_date: str = ""
    isrc: str = ""
    upc: str = ""
    score: Optional[float] = None
    offset: Optional[float] = None
    played: Optional[float] = None
    spotify: str = ""
    deezer: str = ""
    youtube: str = ""


@dataclass
class AIResult:
    available: bool = False
    is_ai: Optional[bool] = None
    probability: Optional[float] = None
    likely_source: str = ""
    prediction: str = ""
    stems: dict = field(default_factory=dict)       # stem -> probability
    sources: list = field(default_factory=list)     # [(source, prob)]
    segments: list = field(default_factory=list)    # [dict]


@dataclass
class Report:
    name: str
    state: int
    state_text: str
    duration: Optional[float]
    tracks: list
    ai: AIResult
    raw: dict

    @property
    def has_copyright_match(self) -> bool:
        return bool(self.tracks)


def _int(v, default=0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _num(v) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        s = str(v).strip().rstrip("%")
        return float(s)
    except ValueError:
        return None


def _pct(v) -> Optional[float]:
    """ai_probability vjen si përqindje (0–100), p.sh. 97.3 ose "97.3%"."""
    n = _num(v)
    if n is None:
        return None
    return max(0.0, min(100.0, n))


def _names(items) -> str:
    if not items:
        return ""
    if isinstance(items, list):
        return ", ".join(str(a.get("name", a)) if isinstance(a, dict) else str(a) for a in items)
    return str(items)


def _ext_link(meta: dict, key: str) -> str:
    m = (meta or {}).get(key)
    if isinstance(m, list):
        m = m[0] if m else None
    if not isinstance(m, dict):
        return ""
    if key == "spotify":
        tid = (m.get("track") or {}).get("id")
        return f"https://open.spotify.com/track/{tid}" if tid else ""
    if key == "deezer":
        tid = (m.get("track") or {}).get("id")
        return f"https://www.deezer.com/track/{tid}" if tid else ""
    if key == "youtube":
        vid = m.get("vid")
        return f"https://www.youtube.com/watch?v={vid}" if vid else ""
    return ""


def parse_tracks(results: dict) -> list:
    out, seen = [], set()
    for item in (results or {}).get("music") or []:
        res = item.get("result", item) if isinstance(item, dict) else {}
        if not isinstance(res, dict) or not res.get("title"):
            continue
        ext = res.get("external_ids") or {}
        meta = res.get("external_metadata") or {}
        album = res.get("album")
        t = Track(
            title=str(res.get("title", "")),
            artists=_names(res.get("artists")),
            album=album.get("name", "") if isinstance(album, dict) else str(album or ""),
            label=str(res.get("label") or ""),
            release_date=str(res.get("release_date") or ""),
            isrc=str(ext.get("isrc") or ""),
            upc=str(ext.get("upc") or ""),
            score=_num(res.get("score")),
            offset=_num(item.get("offset")),
            played=_num(item.get("played_duration")),
            spotify=_ext_link(meta, "spotify"),
            deezer=_ext_link(meta, "deezer"),
            youtube=_ext_link(meta, "youtube"),
        )
        key = (t.isrc or t.title.lower(), t.artists.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    out.sort(key=lambda t: -(t.score or 0))
    return out


def parse_ai(results: dict) -> AIResult:
    items = (results or {}).get("ai_detection") or []
    if isinstance(items, dict):
        items = [items]
    items = [i for i in items if isinstance(i, dict)]
    if not items:
        return AIResult()

    ai = AIResult(available=True)
    for i in items:
        p = _pct(i.get("ai_probability"))
        if p is not None:
            ai.stems[str(i.get("stem") or "original")] = p

    main = next((i for i in items if (i.get("stem") or "original") == "original"), None)
    if main is None:
        main = max(items, key=lambda i: _pct(i.get("ai_probability")) or 0)

    ai.probability = _pct(main.get("ai_probability"))
    ai.prediction = str(main.get("prediction") or "")
    ai.likely_source = str(main.get("likely_source") or "")
    if ai.prediction in ("ai_generated", "human"):
        ai.is_ai = ai.prediction == "ai_generated"
    elif ai.probability is not None:
        ai.is_ai = ai.probability >= AI_THRESHOLD

    srcs = []
    for s in main.get("source_probabilities") or []:
        if isinstance(s, dict):
            p = _pct(s.get("probability"))
            if p is not None:
                srcs.append((str(s.get("source", "?")), p))
    ai.sources = sorted(srcs, key=lambda x: -x[1])

    for seg in main.get("segments") or []:
        if isinstance(seg, dict):
            ai.segments.append({
                "Nga (s)": _num(seg.get("start")),
                "Deri (s)": _num(seg.get("end")),
                "Vlerësimi": seg.get("prediction", ""),
                "Burimi": seg.get("likely_source", ""),
                "AI %": _pct(seg.get("ai_probability")),
            })
    return ai


def parse_report(obj: dict, fallback_name: str = "") -> Report:
    state = _int(obj.get("state"), 0)
    results = obj.get("results") or {}
    if isinstance(results, list):
        results = results[0] if results else {}
    return Report(
        name=str(obj.get("name") or fallback_name),
        state=state,
        state_text=STATE_TEXT.get(state, f"Gjendje {state}"),
        duration=_num(obj.get("duration")),
        tracks=parse_tracks(results),
        ai=parse_ai(results),
        raw=obj,
    )
