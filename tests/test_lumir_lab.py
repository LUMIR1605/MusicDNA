import json
import socket
import sqlite3
import subprocess
import wave

import numpy as np
import pytest

import lumir_lab as lab

SR = 16000


def wav(path, values):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, SR, 0, "NONE", "NONE"))
        out.writeframes((values*16000).astype("<i2").tobytes())
    return str(path)


def test_voice():
    t = np.arange(4*SR)/SR
    frequency = 220*2**(30*np.sin(2*np.pi*5*t)/1200)
    x = np.sin(2*np.pi*np.cumsum(frequency)/SR)
    x[SR:SR+SR//2] = 0
    result = lab.voice(x[:, None], SR)
    assert result["status"] == "uncertain"
    assert result["phrase_candidates"] == 2
    assert result["f0_hz_p05_median_p95"][1] == pytest.approx(220, abs=3)
    assert result["vibrato"]["rate_hz"] == pytest.approx(5, abs=.5)
    assert 15 < result["vibrato"]["amplitude_cents"] < 40
    assert result["hnr_proxy_db"] > 10
    assert sum(result["spectral_shares"]) == pytest.approx(1)
    assert lab.voice(np.zeros((SR, 1)), SR)["status"] == "unavailable"
    noise = np.random.default_rng(9).normal(0, .1, (SR, 1))
    assert lab.voice(noise, SR)["status"] == "unavailable"


def test_sections_and_pulse():
    t = np.arange(8*SR)/SR
    x = .3*np.sin(2*np.pi*80*t)
    x[2*SR:4*SR] = 0
    x[::SR//2] += 1
    result = lab.emotion(np.tile(x, 2)[:, None], SR)
    assert [2, 4] in result["low_drop_return_s"]
    assert result["closest_sections_s_mae_db"] == [[8, 0, 0.0]]
    assert result["climax_candidates_s"]
    assert lab.pulse(np.tile(np.r_[1., np.zeros(24)], 20)) > .9
    silent = lab.emotion(np.zeros((SR*5, 1)), SR)
    assert silent["pulse_clarity"] is None and not silent["climax_candidates_s"]


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lab, "DB", tmp_path/"study.sqlite3")
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)

    def run(*argv):
        lab.main(argv)
        return json.loads(capsys.readouterr().out)

    mix = wav(tmp_path/"mix.wav", np.zeros(SR*2))
    stem = wav(tmp_path/"stem.wav", np.sin(2*np.pi*220*np.arange(SR*2)/SR))
    key = run("add", mix)
    assert run("add", mix) == key
    assert run("show", key)["voice"]["status"] == "unavailable"
    with pytest.raises(ValueError):
        run("add", mix, "--stem", mix)
    with pytest.raises(ValueError):
        run("add", "https://example.invalid/a.wav")
    other = run("add", mix, "--stem", stem)
    assert other != key and len(run("list")) == 2
    assert run("show", other)["voice"]["vibrato"]["status"] == "unavailable"
    for phase in ("T0", "T24", "T7"):
        run("rate", key, "P0001", phase, "test", "25-34", "1", "1", "2", "3", "4", "5")
    with pytest.raises(sqlite3.IntegrityError):
        run("rate", key, "P0001", "T0", "test", "25-34", "1", *["2"]*5)
    run("rate", key, "P0002", "T0", "test", "25-34", "1", *["3"]*5)
    first, second = run("compare", key, other)
    assert not second["ratings"] and len(first["ratings"]) == 3
    assert first["ratings"][0]["scales"]["emotion"] == dict(n=2, mean=2., se=1.)
    assert first["ratings"][1]["scales"]["memory"]["se"] is None
    assert not calls

def test_legacy_local_boundary(tmp_path, monkeypatch):
    from core import ingestion, publication, paths
    from core.launcher_service import run_add

    with pytest.raises(ingestion.IngestionError):
        run_add("https://example.invalid/file", print)
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError

    for name in ("download_url_audio", "inspect_url", "publish_pending_results"):
        monkeypatch.setattr(ingestion, name, forbidden)
    monkeypatch.setattr(publication, "_run_git", forbidden)
    monkeypatch.setattr(paths, "data_root", lambda: tmp_path/"data")
    monkeypatch.setattr(ingestion, "_create_report_workspace", lambda *args: None)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    paths.write_json_atomic(paths.ingestion_state_path(),
                            {"version": 1, "items": {"pending": {"stage": "failed"}}})
    source = wav(tmp_path/"check.wav", np.sin(2*np.pi*220*np.arange(5*SR)/SR))
    assert run_add(source, print).status == "completed"
    assert run_add(source, print).status == "duplicate"
    state = json.loads(paths.ingestion_state_path().read_bytes())
    assert state["items"]["pending"] == {"stage": "failed"}
    assert not calls
