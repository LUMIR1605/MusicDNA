"""Local WAV measurements and listener study. No network or playback."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import wave

import numpy as np

VERSION = "lumir-lab-2.0"
DB = Path(__file__).resolve().parent / "local-data" / "study.sqlite3"
SCALES = ("emotion", "groove", "pleasure", "memory", "return_intent")


def read_pcm(name):
    path = Path(name)
    if "://" in name or name.replace("\\", "/").startswith("//"):
        raise ValueError("Local WAV required")
    if path.suffix.lower() != ".wav" or path.drive.startswith("\\\\"):
        raise ValueError("Local WAV required")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        with wave.open(stream) as wav:
            sr, n, channels = wav.getframerate(), wav.getnframes(), wav.getnchannels()
            if (wav.getsampwidth() != 2 or channels not in (1, 2)
                    or not 16000 <= sr <= 48000 or not sr <= n <= 600 * sr):
                raise ValueError("PCM16 mono/stereo, 16-48 kHz, 1-600 seconds")
            x = np.frombuffer(wav.readframes(n), "<i2").reshape(n, channels)
    return x.astype(np.float32) / 32768, sr, digest


def db(power):
    return 10 * np.log10(np.maximum(power, 1e-12))


def runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False].astype(int)))
    return edges.reshape(-1, 2)


def pitch(frame, sr):
    """Overlap-normalized autocorrelation, earliest strong periodic lag."""
    x = frame.astype(float) - frame.mean()
    power = np.r_[0, np.cumsum(x*x)]
    ac = np.fft.irfft(abs(np.fft.rfft(x, 2*len(x)))**2)
    lag = np.arange(max(1, int(sr/900)-1), int(sr/70)+2)
    corr = ac[lag] / np.sqrt(np.maximum(power[-lag-1]*(power[-1]-power[lag]), 1e-20))
    peaks = np.flatnonzero((corr[1:-1] > corr[:-2]) & (corr[1:-1] >= corr[2:])) + 1
    if not len(peaks):
        return np.nan, np.nan
    strong = peaks[corr[peaks] >= max(.65, .92*corr[peaks].max())]
    if not len(strong):
        return np.nan, np.nan
    i = strong[0]
    a, b, c = corr[i-1:i+2]
    offset = .5*(a-c)/(a-2*b+c)
    return sr/(lag[i]+offset), float(db(b/max(1-b, 1e-6)))


def modulation(cents, fps):
    size = round(2*fps)
    estimates = []
    for start, stop in runs(np.isfinite(cents)):
        for i in range(start, stop-size+1, size):
            segment = cents[i:i+size]
            if np.ptp(segment) > 250:
                continue
            spectrum = abs(np.fft.rfft((segment-segment.mean())*np.hanning(size)))
            k = 1 + spectrum[1:].argmax()
            hz = k*fps/size
            if 4 <= hz <= 8 and spectrum[k]**2 > .35*np.sum(spectrum**2):
                span = np.diff(np.percentile(segment, [5, 95]))[0]
                if span >= 10:
                    estimates.append((hz, span))
    if not estimates:
        return {"status": "unavailable"}
    hz, span = np.median(estimates, axis=0)
    return dict(status="candidate", rate_hz=hz, span_cents=span,
                amplitude_cents=span/2, windows=len(estimates))


def voice(audio, sr):
    if audio is None:
        return dict(status="unavailable", reason="no_separate_stem")
    x = audio.mean(axis=1)
    hop, width = round(.01*sr), round(.05*sr)
    frames = np.lib.stride_tricks.sliding_window_view(x, width)[::hop]
    levels = np.array([db(np.mean(f*f)) for f in frames])
    active = levels > max(-60, np.percentile(levels, 95)-35)
    flags = ["user_declared_stem", "isolation_unverified"]
    if np.max(abs(audio)) >= .999:
        flags.append("possible_clipping")
    f0, hnr = np.array([pitch(f, sr) if ok else (np.nan, np.nan)
                        for f, ok in zip(frames, active)]).T
    valid = np.isfinite(f0)
    coverage = float(valid.mean())
    if valid.sum() < 30 or valid.sum() < .25*active.sum():
        return dict(status="unavailable", flags=flags+["weak_periodicity"], coverage=coverage)
    cents = 1200*np.log2(f0/np.nanmedian(f0))
    steps = np.diff(cents)
    steps = abs(steps[np.isfinite(steps)])
    phrases = runs(active)
    gaps = (phrases[1:, 0]-phrases[:-1, 1])*hop/sr
    pauses = gaps[gaps >= .25]
    frequencies = np.fft.rfftfreq(width, 1/sr)
    energy = np.zeros(len(frequencies))
    window = np.hanning(width)
    for i in np.flatnonzero(valid)[::5]:
        energy += abs(np.fft.rfft(frames[i]*window))**2
    shares = np.bincount(np.digitize(frequencies, [500, 2500]), weights=energy)
    return dict(status="uncertain", flags=flags, coverage=coverage,
                f0_hz_p05_median_p95=np.nanpercentile(f0, [5, 50, 95]).tolist(),
                median_abs_step_cents=float(np.median(steps)) if len(steps) else None,
                rms_dbfs_median=float(np.median(levels[active])),
                hnr_proxy_db=float(np.nanmedian(hnr)), spectral_shares=(shares/shares.sum()).tolist(),
                phrase_candidates=1+len(pauses), internal_pauses_s=pauses.tolist(),
                vibrato=modulation(cents, sr/hop))


def pulse(envelope):
    onset = np.maximum(0, np.diff(envelope))
    if len(onset) < 200 or np.count_nonzero(onset > .15*onset.max()) < 4:
        return None
    x = onset-onset.mean()
    return float(max(0, max(x[k:] @ x[:-k] for k in range(15, 51)) / (x @ x + 1e-20)))


def emotion(audio, sr):
    """One-second energy bins with channel powers summed before averaging."""
    bins, envelope = [], []
    freq = np.fft.rfftfreq(sr, 1/sr)
    labels = np.digitize(freq, [150, 2000])
    window = np.hanning(sr)[:, None]
    for i in range(len(audio)//sr):
        block = audio[i*sr:(i+1)*sr]
        power = np.mean(abs(np.fft.rfft(block*window, axis=0))**2, axis=1)
        bands = np.bincount(labels, weights=power)*2/(sr*np.sum(window**2))
        bins.append([np.mean(block**2), *bands])
        envelope.extend([np.sqrt(np.mean(f*f)) for f in np.array_split(block, 50)])
    levels = db(np.array(bins))
    rms, bass = levels[:, 0], levels[:, 1]
    contrast = np.percentile(rms, 90)-np.percentile(rms, 10)
    events = []
    for i, j in runs(bass < np.percentile(bass, 80)-10):
        if i and j < len(bass) and bass[j] > -70:
            events.append([int(i), int(j)])
    sections = [levels[i:i+8, 1:] for i in range(0, len(levels)-7, 8)]
    matches = []
    for i, section in enumerate(sections):
        if not i or section.max() < -70:
            continue
        distances = [np.mean(abs(section-other)) for other in sections[:i]]
        matches.append([8*i, 8*int(np.argmin(distances)), float(min(distances))])
    return dict(status="estimated" if rms.max() > -70 else "unavailable",
                rms_low_mid_high_dbfs=levels.tolist(), contrast_db=float(contrast),
                low_drop_return_s=events, pulse_clarity=pulse(np.array(envelope)),
                closest_sections_s_mae_db=matches,
                climax_candidates_s=[int(rms.argmax())] if contrast > 3 and rms.max() > -60 else [])


def analyze(mix, stem=None):
    x, sr, digest = read_pcm(mix)
    y, rate, vocal = read_pcm(stem) if stem else (None, sr, None)
    if vocal == digest or (y is not None and np.array_equal(x, y)):
        raise ValueError("Mix cannot serve as its own isolated stem")
    key = hashlib.sha256(f"{VERSION}:{digest}:{vocal}".encode()).hexdigest()[:24]
    return dict(id=key, version=VERSION, mix_sha256=digest, stem_sha256=vocal,
                voice=voice(y, rate), emotion=emotion(x, sr))


def summary(rows):
    values = np.array(rows, float)
    return {key: dict(mean=float(col.mean()), n=len(col),
                      se=float(col.std(ddof=1)/np.sqrt(len(col))) if len(col)>1 else None)
            for key, col in zip(SCALES, values.T)}


def compare(conn, ids):
    result = []
    for key in ids:
        row = conn.execute("SELECT payload FROM cards WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Unknown card")
        card = json.loads(row[0])
        e = card["emotion"]
        groups = {}
        for phase, genre, age, exposure, scores in conn.execute(
                "SELECT phase,genre,age,exposure,scores FROM ratings WHERE card=?", (key,)):
            groups.setdefault((phase, genre, age, exposure), []).append(json.loads(scores))
        result.append(dict(id=key, version=card["version"], voice=card["voice"],
                           contrast_db=e["contrast_db"], pulse=e["pulse_clarity"],
                           band_medians_dbfs=np.median(e["rms_low_mid_high_dbfs"], axis=0).tolist(),
                           ratings=[dict(phase=p, genre=g, age=a, exposure=n, scales=summary(rows))
                                    for (p, g, a, n), rows in sorted(groups.items())]))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add")
    add.add_argument("mix")
    add.add_argument("--stem")
    sub.add_parser("list")
    show = sub.add_parser("show")
    show.add_argument("card")
    comp = sub.add_parser("compare")
    comp.add_argument("ids", nargs="+")
    rate = sub.add_parser("rate")
    rate.add_argument("card")
    rate.add_argument("participant", help="Random study code only")
    rate.add_argument("phase", choices=["T0", "T24", "T7"])
    rate.add_argument("genre")
    rate.add_argument("age", choices=["18-24", "25-34", "35-49", "50+", "unknown"])
    rate.add_argument("exposure", type=int)
    rate.add_argument("scores", type=int, nargs=5, help=", ".join(SCALES))
    args = parser.parse_args(argv)
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    try:
        conn.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY, payload TEXT);
            CREATE TABLE IF NOT EXISTS ratings(
              card TEXT REFERENCES cards(id), participant TEXT, phase TEXT,
              genre TEXT, age TEXT, exposure INTEGER, scores TEXT,
              PRIMARY KEY(card,participant,phase));
        """)
        with conn:
            if args.cmd == "add":
                card = analyze(args.mix, args.stem)
                conn.execute("INSERT OR IGNORE INTO cards VALUES (?,?)",
                             (card["id"], json.dumps(card, allow_nan=False)))
                result = card["id"]
            elif args.cmd == "list":
                result = [r[0] for r in conn.execute("SELECT id FROM cards")]
            elif args.cmd == "show":
                row = conn.execute("SELECT payload FROM cards WHERE id=?", (args.card,)).fetchone()
                if not row:
                    raise ValueError("Unknown card")
                result = json.loads(row[0])
            elif args.cmd == "compare":
                result = compare(conn, args.ids)
            else:
                if (not re.fullmatch(r"P[0-9]{4,8}", args.participant)
                        or not re.fullmatch(r"[\w-]{1,32}", args.genre)
                        or args.exposure < 0 or not all(1 <= v <= 7 for v in args.scores)):
                    raise ValueError("Check study code, genre, exposure and scales")
                conn.execute("INSERT INTO ratings VALUES (?,?,?,?,?,?,?)",
                             (args.card, args.participant, args.phase, args.genre,
                              args.age, args.exposure, json.dumps(args.scores)))
                result = "saved"
        print(json.dumps(result, indent=2, allow_nan=False))
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, wave.Error, EOFError, sqlite3.Error) as error:
        raise SystemExit(f"Check local input or duplicate rating ({type(error).__name__})")
