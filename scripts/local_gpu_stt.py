"""Local GPU WhisperX + Wav2Vec2 Alignment + ECAPA-TDNN Speaker Diarization server."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import tempfile
import time
from pathlib import Path
from typing import Any

import av
import numpy as np
from fastapi import FastAPI, File, Form, UploadFile
from sklearn.cluster import AgglomerativeClustering, KMeans


def _register_nvidia_dlls() -> None:
    if sys.platform != "win32":
        return
    site_packages = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for sub in ("cublas/bin", "cudnn/bin"):
        dll_dir = site_packages / sub
        if dll_dir.is_dir():
            os.add_dll_directory(str(dll_dir))
            os.environ["PATH"] = f"{dll_dir}{os.pathsep}{os.environ.get('PATH', '')}"


_register_nvidia_dlls()

import torch  # noqa: E402
import whisperx  # noqa: E402
from speechbrain.inference.speaker import EncoderClassifier  # noqa: E402

MODEL_NAME = os.getenv("STT_MODEL", "large-v3")
USER_GENDER = os.getenv("USER_VOICE_GENDER", "male").lower()
SAMPLE_RATE = 16000
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
COMPUTE_TYPE = "float16" if DEVICE == "cuda" else "int8"

app = FastAPI(title="PulseRoute WhisperX + ECAPA-TDNN STT")
_whisper_model: Any = None
_align_model: Any = None
_align_meta: Any = None
_spk_encoder: Any = None


def _get_models() -> tuple[Any, Any, Any, Any]:
    global _whisper_model, _align_model, _align_meta, _spk_encoder
    if _whisper_model is None:
        _whisper_model = whisperx.load_model(
            MODEL_NAME,
            DEVICE,
            compute_type=COMPUTE_TYPE,
            language="ko",
            asr_options={
                "initial_prompt": "여보세요? 응, 지금 학교야. 아 오케이, 그럼 이따가 보자. 끊을게.",
                "temperatures": [0.0],
            },
        )
    if _align_model is None:
        _align_model, _align_meta = whisperx.load_align_model(language_code="ko", device=DEVICE)
    if _spk_encoder is None:
        _spk_encoder = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            run_opts={"device": DEVICE},
        )
    return _whisper_model, _align_model, _align_meta, _spk_encoder


def _decode_pcm16k(path: str) -> np.ndarray:
    chunks: list[np.ndarray] = []
    with av.open(path, mode="r") as container:
        resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(audio=0):
            for out_frame in resampler.resample(frame):
                arr = out_frame.to_ndarray().reshape(-1).astype(np.float32) / 32768.0
                if len(arr):
                    chunks.append(arr)
        for out_frame in resampler.resample(None):
            arr = out_frame.to_ndarray().reshape(-1).astype(np.float32) / 32768.0
            if len(arr):
                chunks.append(arr)
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.clip(np.concatenate(chunks), -1.0, 1.0)


def _estimate_f0_and_rms(y: np.ndarray) -> tuple[float, float]:
    if len(y) < 400:
        return 150.0, 0.01
    rms = float(np.sqrt(np.mean(y * y)) + 1e-9)
    win = int(0.03 * SAMPLE_RATE)
    hop = int(0.015 * SAMPLE_RATE)
    min_lag = int(SAMPLE_RATE / 320)
    max_lag = int(SAMPLE_RATE / 70)
    f0s: list[float] = []
    for start in range(0, max(1, len(y) - win), hop):
        frame = y[start : start + win]
        if float(np.mean(frame * frame)) < (rms * rms * 0.15):
            continue
        frame = frame - np.mean(frame)
        acf = np.correlate(frame, frame, mode="full")[len(frame) - 1 :]
        if acf[0] <= 1e-8:
            continue
        sub = acf[min_lag : min(max_lag + 1, len(acf))]
        if len(sub) == 0:
            continue
        best_idx = int(np.argmax(sub))
        if sub[best_idx] / acf[0] > 0.35:
            f0s.append(float(SAMPLE_RATE / (min_lag + best_idx)))
    return (float(np.median(f0s)) if f0s else 150.0), rms


def _words_to_clauses(word_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clauses: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for wd in word_segments:
        txt = str(wd.get("word") or "").strip()
        if not txt:
            continue
        st = float(wd.get("start") or (cur[-1]["end"] if cur else 0.0))
        et = float(wd.get("end") or (st + 0.2))
        if cur and (st - cur[-1]["end"] >= 0.55):
            clauses.append({
                "start": cur[0]["start"],
                "end": cur[-1]["end"],
                "text": " ".join(x["w"] for x in cur),
            })
            cur = []
        cur.append({"start": st, "end": et, "w": txt})
        if txt[-1] in ".?!":
            clauses.append({
                "start": cur[0]["start"],
                "end": cur[-1]["end"],
                "text": " ".join(x["w"] for x in cur),
            })
            cur = []
    if cur:
        clauses.append({
            "start": cur[0]["start"],
            "end": cur[-1]["end"],
            "text": " ".join(x["w"] for x in cur),
        })
    return clauses


def _diarize_with_ecapa(
    pcm: np.ndarray,
    segments: list[dict[str, Any]],
    spk_encoder: Any,
    me_embedding: np.ndarray | None = None,
    me_f0: float = 0.0,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    embs: list[np.ndarray] = []

    for seg in segments:
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        st = float(seg.get("start") or 0.0)
        et = float(seg.get("end") or (st + 0.6))
        s_idx = max(0, int(st * SAMPLE_RATE))
        e_idx = min(len(pcm), int(et * SAMPLE_RATE))
        clip = pcm[s_idx:e_idx]
        dur = len(clip) / float(SAMPLE_RATE)
        f0, rms = _estimate_f0_and_rms(clip)
        measured_f0 = len(clip) >= 400 and abs(f0 - 150.0) > 1e-6
        if len(clip) < int(0.35 * SAMPLE_RATE):
            pad = np.zeros(int(0.4 * SAMPLE_RATE), dtype=np.float32)
            pad[: len(clip)] = clip
            clip = pad

        with torch.no_grad():
            wav_tensor = torch.tensor(clip, dtype=torch.float32, device=DEVICE).unsqueeze(0)
            emb = spk_encoder.encode_batch(wav_tensor).squeeze().detach().cpu().numpy()
        norm = np.linalg.norm(emb) + 1e-9
        embs.append(emb / norm)
        items.append({
            "start": round(st, 2),
            "end": round(et, 2),
            "dur": dur,
            "f0": round(f0, 1),
            "measured_f0": measured_f0,
            "rms": rms,
            "text": txt,
        })

    if not items:
        return []
    if len(items) == 1:
        is_me = items[0]["f0"] <= 165.0 if USER_GENDER == "male" else items[0]["f0"] > 165.0
        return [{
            "speaker": "me" if is_me else "caller",
            "start": items[0]["start"],
            "end": items[0]["end"],
            "f0_hz": items[0]["f0"],
            "text": items[0]["text"],
        }]

    emb_mat = np.vstack(embs)
    if me_embedding is not None and len(me_embedding) == emb_mat.shape[1]:
        sims = emb_mat @ me_embedding
        sim_med = float(np.median(sims))
        turns_enrolled: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            score = float(sims[idx])
            if me_f0 > 0 and item["measured_f0"]:
                f0_diff = abs(item["f0"] - me_f0)
                is_me = (score >= max(0.32, sim_med - 0.05)) and (f0_diff <= 42.0)
                if f0_diff <= 22.0 and score >= 0.25:
                    is_me = True
            else:
                is_me = score >= max(0.34, sim_med)
            spk = "me" if is_me else "caller"
            if turns_enrolled and turns_enrolled[-1]["speaker"] == spk and (item["start"] - turns_enrolled[-1]["end"]) < 1.2:
                turns_enrolled[-1]["text"] += " " + item["text"]
                turns_enrolled[-1]["end"] = item["end"]
            else:
                turns_enrolled.append({
                    "speaker": spk,
                    "start": item["start"],
                    "end": item["end"],
                    "f0_hz": item["f0"],
                    "text": item["text"],
                })
        return turns_enrolled

    valid_idx = [i for i, it in enumerate(items) if it["dur"] >= 0.45]
    if len(valid_idx) >= 2:
        km = KMeans(n_clusters=2, n_init=20, random_state=42).fit(emb_mat[valid_idx])
        c0 = km.cluster_centers_[0] / (np.linalg.norm(km.cluster_centers_[0]) + 1e-9)
        c1 = km.cluster_centers_[1] / (np.linalg.norm(km.cluster_centers_[1]) + 1e-9)
        labels = [0 if float(emb_mat[i] @ c0) >= float(emb_mat[i] @ c1) else 1 for i in range(len(items))]
    else:
        labels = list(
            AgglomerativeClustering(
                n_clusters=2,
                metric="cosine",
                linkage="average",
            ).fit_predict(emb_mat)
        )
        valid_idx = list(range(len(items)))

    c0_f0_list = [items[i]["f0"] for i in valid_idx if labels[i] == 0]
    c1_f0_list = [items[i]["f0"] for i in valid_idx if labels[i] == 1]
    if not c0_f0_list or not c1_f0_list:
        c0_f0_list = [items[i]["f0"] for i, lb in enumerate(labels) if lb == 0] or [150.0]
        c1_f0_list = [items[i]["f0"] for i, lb in enumerate(labels) if lb == 1] or [150.0]

    c0_f0 = float(np.median(c0_f0_list))
    c1_f0 = float(np.median(c1_f0_list))
    c0_rms = float(np.median([items[i]["rms"] for i, lb in enumerate(labels) if lb == 0] or [0.01]))
    c1_rms = float(np.median([items[i]["rms"] for i, lb in enumerate(labels) if lb == 1] or [0.01]))

    f0_sep = abs(c0_f0 - c1_f0)
    mid_f0 = (c0_f0 + c1_f0) / 2.0
    if f0_sep >= 12.0:
        me_cluster = (0 if c0_f0 < c1_f0 else 1) if USER_GENDER == "male" else (0 if c0_f0 > c1_f0 else 1)
    else:
        me_cluster = 0 if c0_rms >= c1_rms else 1

    turns: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if f0_sep >= 25.0 and item["measured_f0"] and abs(item["f0"] - mid_f0) >= 10.0:
            is_me = (item["f0"] < mid_f0) if USER_GENDER == "male" else (item["f0"] > mid_f0)
            spk = "me" if is_me else "caller"
        else:
            spk = "me" if int(labels[idx]) == me_cluster else "caller"
        if turns and turns[-1]["speaker"] == spk and (item["start"] - turns[-1]["end"]) < 1.2:
            turns[-1]["text"] += " " + item["text"]
            turns[-1]["end"] = item["end"]
        else:
            turns.append({
                "speaker": spk,
                "start": item["start"],
                "end": item["end"],
                "f0_hz": item["f0"],
                "text": item["text"],
            })
    return turns


@app.on_event("startup")
def _warmup() -> None:
    _get_models()


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "model": MODEL_NAME,
        "device": f"{DEVICE}:{COMPUTE_TYPE}",
        "diarization": "whisperx-wav2vec2-ecapa-tdnn",
    }


@app.post("/enroll")
async def enroll(file: UploadFile = File(...)) -> dict[str, Any]:
    raw = await file.read()
    if not raw:
        return {"ok": False, "error": "empty audio"}
    suffix = Path(file.filename or "enroll.webm").suffix or ".webm"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(raw)
        tmp_path = tmp.name
    try:
        _, _, _, spk_enc = _get_models()
        pcm = _decode_pcm16k(tmp_path)
        if len(pcm) < int(0.5 * SAMPLE_RATE):
            return {"ok": False, "error": "audio too short"}
        f0, _ = _estimate_f0_and_rms(pcm)
        with torch.no_grad():
            wav_tensor = torch.tensor(pcm, dtype=torch.float32, device=DEVICE).unsqueeze(0)
            emb = spk_enc.encode_batch(wav_tensor).squeeze().detach().cpu().numpy()
        norm = np.linalg.norm(emb) + 1e-9
        emb_list = [round(float(x), 6) for x in (emb / norm)]
        return {"ok": True, "embedding": emb_list, "f0_hz": round(float(f0), 1), "duration": round(len(pcm) / float(SAMPLE_RATE), 2)}
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


@app.post("/transcribe")
async def transcribe(
    file: UploadFile = File(...),
    language: str = Form("ko"),
    me_embedding: str = Form(""),
    me_f0: float = Form(0.0),
) -> dict[str, Any]:
    raw = await file.read()
    if not raw:
        return {"ok": False, "text": "", "error": "empty audio"}

    suffix = Path(file.filename or "call.m4a").suffix or ".m4a"
    t0 = time.perf_counter()
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(raw)
        tmp_path = tmp.name

    try:
        w_model, a_model, a_meta, spk_enc = _get_models()
        pcm = _decode_pcm16k(tmp_path)
        peak = float(np.max(np.abs(pcm))) if len(pcm) else 0.0
        result = w_model.transcribe(
            pcm,
            batch_size=16,
            language=language or "ko",
            task="transcribe",
        )
        raw_segs = result.get("segments") or []
        segs_for_diarize = raw_segs
        if raw_segs:
            try:
                aligned = whisperx.align(
                    raw_segs,
                    a_model,
                    a_meta,
                    pcm,
                    DEVICE,
                    return_char_alignments=False,
                )
                if aligned and aligned.get("word_segments"):
                    clauses = _words_to_clauses(aligned["word_segments"])
                    if clauses:
                        segs_for_diarize = clauses
                elif aligned and aligned.get("segments"):
                    segs_for_diarize = aligned["segments"]
            except Exception as _al_err:
                print(f"[STT] align fallback: {_al_err}", flush=True)
        me_vec = None
        if me_embedding.strip():
            try:
                import json as _json
                arr = np.array(_json.loads(me_embedding), dtype=np.float32)
                if arr.ndim == 1 and len(arr) > 0:
                    me_vec = arr / (np.linalg.norm(arr) + 1e-9)
            except Exception:
                me_vec = None
        turns = _diarize_with_ecapa(pcm, segs_for_diarize, spk_enc, me_embedding=me_vec, me_f0=float(me_f0 or 0.0))
        text = " ".join(t["text"] for t in turns).strip()
        if not text and raw_segs:
            text = " ".join(str(s.get("text") or "").strip() for s in raw_segs).strip()
        elapsed = round(time.perf_counter() - t0, 2)
        print(f"[STT] file={file.filename} pcm={len(pcm)} peak={peak:.3f} raw_segs={len(raw_segs)} turns={len(turns)} elapsed={elapsed}s", flush=True)
        return {
            "ok": True,
            "text": text,
            "turns": turns,
            "duration": round(len(pcm) / float(SAMPLE_RATE), 2),
            "elapsed_sec": elapsed,
            "device": f"{DEVICE}:{COMPUTE_TYPE}",
            "model": MODEL_NAME,
            "diarization": "whisperx-wav2vec2-ecapa-tdnn",
        }
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("STT_PORT", "9001")))
