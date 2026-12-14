"""Song Check — kontrollo copyright-in dhe nëse një këngë është bërë nga njeri apo AI.

Nisja lokale:  streamlit run app.py
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime

import streamlit as st

from acr_client import ACRClient, ACRError, REGIONS, AI_THRESHOLD, parse_report

st.set_page_config(page_title="Song Check", page_icon="🎵", layout="centered")

st.markdown("""
<style>
.block-container{max-width:860px;padding-top:2rem}
.verdict{border-radius:14px;padding:16px 18px;margin:6px 0 4px;border:1px solid rgba(128,128,128,.25)}
.verdict h4{margin:0 0 4px;font-size:1.05rem}
.verdict p{margin:0;opacity:.85;font-size:.92rem}
.ok{background:rgba(22,163,74,.10);border-color:rgba(22,163,74,.45)}
.warn{background:rgba(234,88,12,.10);border-color:rgba(234,88,12,.45)}
.bad{background:rgba(220,38,38,.10);border-color:rgba(220,38,38,.45)}
.neutral{background:rgba(100,116,139,.10)}
.small{font-size:.82rem;opacity:.7}
</style>
""", unsafe_allow_html=True)


# ------------------------------------------------------------ password

def _secret(key, default=""):
    try:
        return st.secrets.get(key, default)
    except Exception:
        return default


APP_PASSWORD = _secret("APP_PASSWORD")
if APP_PASSWORD and not st.session_state.get("auth"):
    st.title("🎵 Song Check")
    pw = st.text_input("Fjalëkalimi", type="password")
    if st.button("Hyr", type="primary"):
        if pw == APP_PASSWORD:
            st.session_state.auth = True
            st.rerun()
        else:
            st.error("Fjalëkalim i gabuar.")
    st.stop()


# ------------------------------------------------------------ settings

with st.sidebar:
    st.header("⚙️ Cilësimet")
    token = _secret("ACR_TOKEN")
    container = _secret("ACR_CONTAINER_ID")
    region_secret = _secret("ACR_REGION", "eu-west-1")

    if token and container:
        st.success("Çelësat po lexohen nga secrets.")
        region = region_secret
    else:
        token = st.text_input("ACRCloud Bearer token", type="password")
        container = st.text_input("ID e kontejnerit (File Scanning)")
        labels = list(REGIONS)
        idx = list(REGIONS.values()).index(region_secret) if region_secret in REGIONS.values() else 0
        region = REGIONS[st.selectbox("Rajoni i kontejnerit", labels, index=idx)]

    delete_after = st.toggle("Fshi skedarin nga ACRCloud pas analizës", value=True)
    max_wait = st.slider("Prit maksimumi (sekonda)", 60, 900, 300, step=30)
    st.caption("Shiko README.md për si merren tokeni dhe ID e kontejnerit.")

if "history" not in st.session_state:
    st.session_state.history = []


# ------------------------------------------------------------ helpers

def box(kind, title, text):
    st.markdown(f'<div class="verdict {kind}"><h4>{title}</h4><p>{text}</p></div>',
                unsafe_allow_html=True)


def fmt_time(s):
    if s is None:
        return "–"
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


def render(report):
    st.subheader(f"📄 {report.name}")
    meta = [f"Gjendja: {report.state_text}"]
    if report.duration:
        meta.append(f"Kohëzgjatja: {fmt_time(report.duration)}")
    st.markdown(f'<span class="small">{" · ".join(meta)}</span>', unsafe_allow_html=True)

    if report.state < 0 and not report.tracks and not report.ai.available:
        box("neutral", "Nuk ka rezultat", report.state_text +
            ". Provo një skedar tjetër (mp3/wav) ose një pjesë më të gjatë.")
        return

    c1, c2 = st.columns(2)

    # --- copyright
    with c1:
        if report.has_copyright_match:
            t = report.tracks[0]
            owner = t.label or "pronar i regjistruar"
            box("bad", "© Ka copyright",
                f"U gjet: <b>{t.title}</b> — {t.artists}<br>Pronari: {owner}")
        else:
            box("ok", "Nuk u gjet në databazë",
                "S'përputhet me asnjë këngë të njohur. Kjo <b>nuk</b> garanton që është pa copyright.")

    # --- AI
    with c2:
        ai = report.ai
        if not ai.available:
            box("neutral", "AI: pa të dhëna",
                "Aktivizo “AI Music Detection” te kontejneri në ACRCloud.")
        elif ai.is_ai:
            src = f" · burimi i mundshëm: <b>{ai.likely_source}</b>" if ai.likely_source and ai.likely_source.lower() != "human" else ""
            box("warn", f"🤖 Me shumë gjasë AI ({ai.probability:.0f}%)",
                f"Probabiliteti AI ≥ {AI_THRESHOLD:.0f}%{src}")
        else:
            p = f"{ai.probability:.0f}%" if ai.probability is not None else "–"
            box("ok", "🧑‍🎤 Me shumë gjasë nga njeri",
                f"Probabiliteti AI: {p}")

    if report.ai.available and report.ai.probability is not None:
        st.progress(min(1.0, report.ai.probability / 100),
                    text=f"Probabiliteti AI: {report.ai.probability:.1f}%")

    # --- details
    if report.tracks:
        with st.expander(f"🎵 Këngët e gjetura ({len(report.tracks)})", expanded=True):
            for t in report.tracks:
                st.markdown(f"**{t.title}** — {t.artists}")
                rows = {
                    "Albumi": t.album, "Label / pronari": t.label,
                    "Data e publikimit": t.release_date, "ISRC": t.isrc, "UPC": t.upc,
                    "Saktësia": f"{t.score:.0f}/100" if t.score is not None else "",
                    "Pozicioni në skedar": fmt_time(t.offset) if t.offset is not None else "",
                }
                st.markdown("\n".join(f"- {k}: `{v}`" for k, v in rows.items() if v))
                links = [f"[{n}]({u})" for n, u in
                         (("Spotify", t.spotify), ("Deezer", t.deezer), ("YouTube", t.youtube)) if u]
                if links:
                    st.markdown(" · ".join(links))
                st.divider()

    if report.ai.available:
        with st.expander("🤖 Detajet e analizës AI"):
            ai = report.ai
            if len(ai.stems) > 1:
                st.markdown("**Sipas pjesëve të këngës**")
                names = {"original": "E plotë", "vocals": "Vokalet", "accompaniment": "Muzika"}
                for k, v in ai.stems.items():
                    st.progress(min(1.0, v / 100), text=f"{names.get(k, k)}: {v:.1f}%")
            if ai.sources:
                st.markdown("**Gjasat sipas platformës**")
                st.bar_chart({s: p for s, p in ai.sources}, horizontal=True)
            if ai.segments:
                st.markdown("**Sipas segmenteve**")
                st.dataframe(ai.segments, use_container_width=True, hide_index=True)

    with st.expander("JSON origjinal"):
        st.json(report.raw)


def history_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Koha", "Skedari", "Copyright", "Titulli", "Artisti", "Label", "ISRC",
                "AI", "AI %", "Burimi AI"])
    for h in st.session_state.history:
        r = h["report"]
        t = r.tracks[0] if r.tracks else None
        w.writerow([
            h["time"], r.name, "Po" if t else "Nuk u gjet",
            t.title if t else "", t.artists if t else "", t.label if t else "",
            t.isrc if t else "",
            "" if r.ai.is_ai is None else ("AI" if r.ai.is_ai else "Njeri"),
            f"{r.ai.probability:.1f}" if r.ai.probability is not None else "",
            r.ai.likely_source,
        ])
    return buf.getvalue().encode("utf-8-sig")


# ------------------------------------------------------------ main

st.title("🎵 Song Check")
st.caption("Kontrollo nëse një këngë ka copyright dhe nëse është krijuar nga njeri apo nga AI.")

files = st.file_uploader(
    "Ngarko këngë (mp3, wav, m4a, flac, ogg, aac)",
    type=["mp3", "wav", "m4a", "flac", "ogg", "aac", "mp4"],
    accept_multiple_files=True,
)

if st.button("Analizo", type="primary", disabled=not files, use_container_width=True):
    try:
        client = ACRClient(token, container, region)
    except ACRError as e:
        st.error(str(e))
        st.stop()

    for f in files:
        status = st.status(f"Po analizohet {f.name}…", expanded=False)
        try:
            data = f.getvalue()
            if len(data) > 500 * 1024 * 1024:
                raise ACRError("Skedari është mbi 500 MB.")
            status.write("Po ngarkohet…")
            fid = client.upload(data, f.name)
            status.write("Po pritet rezultati…")
            obj = client.wait(fid, max_seconds=max_wait,
                              on_tick=lambda s: status.update(label=f"{f.name} — {int(s)} s"))
            report = parse_report(obj, f.name)
            if delete_after:
                try:
                    client.delete(fid)
                except ACRError:
                    pass
            st.session_state.history.insert(
                0, {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "report": report})
            status.update(label=f"{f.name} — gati", state="complete")
        except ACRError as e:
            status.update(label=f"{f.name} — gabim", state="error")
            st.error(f"{f.name}: {e}")
        except Exception as e:  # rrjeti etj.
            status.update(label=f"{f.name} — gabim", state="error")
            st.error(f"{f.name}: gabim i papritur — {e}")

if st.session_state.history:
    top = st.columns([3, 1, 1])
    top[0].markdown(f"### Rezultatet ({len(st.session_state.history)})")
    top[1].download_button("⬇️ CSV", history_csv(), "song-check.csv", "text/csv",
                           use_container_width=True)
    if top[2].button("Pastro", use_container_width=True):
        st.session_state.history = []
        st.rerun()
    for h in st.session_state.history:
        with st.container(border=True):
            render(h["report"])
else:
    st.info("Ngarko një ose më shumë këngë dhe shtyp **Analizo**.")

st.markdown(
    '<p class="small">Rezultatet vijnë nga ACRCloud. “Nuk u gjet” do të thotë vetëm që kënga '
    'nuk është në databazën e tyre; detektimi i AI jep probabilitet, jo siguri 100%.</p>',
    unsafe_allow_html=True)
