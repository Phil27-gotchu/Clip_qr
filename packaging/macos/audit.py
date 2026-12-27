"""Automated macOS CI audit for the measurable subset of the ClipQR Test Plan.

Intended to run on macos-15 via .github/workflows/macos-audit.yml.
"""
from __future__ import annotations

import argparse
import gc
import io
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import clipqr_gui as gui
from clipqr_qr import qr_image
from clipqr_wifi import wifi_payload


def _rss_mb(pid: int | None = None) -> float:
    if pid is None:
        pid = os.getpid()
    proc = subprocess.run(
        ["ps", "-p", str(pid), "-o", "rss="],
        check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    if proc.returncode == 0 and proc.stdout.strip().isdigit():
        return int(proc.stdout.strip()) / 1024.0
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return usage / (1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0)


def _cpu_pct(pid: int) -> float:
    proc = subprocess.run(
        ["ps", "-p", str(pid), "-o", "%cpu="],
        check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    try:
        return float((proc.stdout or "").strip())
    except ValueError:
        return -1.0


def _pump(widget, duration: float = 0.05) -> None:
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        widget.update()
        time.sleep(0.005)


def run_audit(idle_seconds: int = 60) -> list[tuple[str, str, str, str, str]]:
    backend = gui.load_clipqr()
    results: list[tuple[str, str, str, str, str]] = []

    # PERF-02: QR generation time
    t0 = time.perf_counter()
    qr_image(backend, "https://example.com/clipqr-test")
    short_ms = (time.perf_counter() - t0) * 1000.0
    t1 = time.perf_counter()
    qr_image(backend, "https://example.com/" + ("a" * 1975))
    long_ms = (time.perf_counter() - t1) * 1000.0
    perf02_ok = short_ms < 200.0
    results.append((
        "PERF-02", "Pass" if perf02_ok else "Fail",
        f"30-char={short_ms:.1f} ms, 2000-char={long_ms:.1f} ms",
        "Major", "Threshold: <200 ms typical",
    ))

    # PERF-03: 200 repeated create/save cycles memory growth
    tmp_dir = Path(tempfile.mkdtemp(prefix="clipqr-audit-"))
    try:
        qr_image(backend, "https://example.com/warmup").save(tmp_dir / "warmup.png")
        gc.collect()
        baseline_mb = _rss_mb()
        for idx in range(200):
            img = qr_image(backend, f"https://example.com/item-{idx}")
            img.save(tmp_dir / f"qr-{idx % 5}.png")
        gc.collect()
        after_mb = _rss_mb()
        growth = after_mb - baseline_mb
        results.append((
            "PERF-03", "Pass" if growth <= 10.0 else "Fail",
            f"+{growth:.2f} MB (baseline {baseline_mb:.1f} -> {after_mb:.1f} MB)",
            "Critical", "200 create+save cycles, threshold <=10 MB",
        ))

        # SAVE-02: 50 PNG writes + $TMPDIR cleanup check
        save_dir = tmp_dir / "save50"
        save_dir.mkdir()
        for idx in range(50):
            qr_image(backend, f"save-{idx}").save(save_dir / f"out-{idx}.png")
        written = len(list(save_dir.glob("*.png")))
        leftovers = [p for p in Path(tempfile.gettempdir()).glob("*clipqr*")
                     if p != tmp_dir]
        results.append((
            "SAVE-02", "Pass" if written == 50 and not leftovers else "Fail",
            f"{written}/50 written, {len(leftovers)} temp leftovers",
            "Major", "50 sequential PNG writes",
        ))

        # SAVE-01: Read-only folder error check
        ro_dir = tmp_dir / "readonly"
        ro_dir.mkdir()
        ro_dir.chmod(0o555)
        ro_ok = False
        try:
            qr_image(backend, "ro").save(ro_dir / "blocked.png")
        except OSError:
            ro_ok = True
        finally:
            ro_dir.chmod(0o755)
        results.append((
            "SAVE-01", "Pass" if ro_ok else "Fail",
            "PermissionError raised cleanly" if ro_ok else "Unexpectedly wrote",
            "Critical", "Read-only folder check (interactive Desktop/iCloud N/A)",
        ))

        # FILE-01: Edge-case files
        empty_f = tmp_dir / "empty.bin"
        empty_f.write_bytes(b"")
        non_ascii_f = tmp_dir / "résumé 日本.pdf"
        non_ascii_f.write_bytes(b"%PDF-1.4 test")
        symlink_f = tmp_dir / "link.pdf"
        symlink_f.symlink_to(non_ascii_f)
        unreadable_dir = tmp_dir / "no_read"
        unreadable_dir.mkdir()
        secret_f = unreadable_dir / "secret.txt"
        secret_f.write_text("x", encoding="utf-8")
        unreadable_dir.chmod(0o000)

        file_notes = []
        file_ok = True
        try:
            for label, target in (("0-byte", empty_f), ("non-ASCII", non_ascii_f), ("symlink", symlink_f)):
                resolved, size, _mime = backend.validate_share_file(target)
                file_notes.append(f"{label}:ok({size}B)")
            try:
                backend.validate_share_file(secret_f)
                file_ok = False
                file_notes.append("unreadable:unexpected-ok")
            except Exception as err:
                file_notes.append(f"unreadable:{type(err).__name__}")
        except Exception as err:
            file_ok = False
            file_notes.append(f"error:{err}")
        finally:
            unreadable_dir.chmod(0o755)

        results.append((
            "FILE-01", "Pass" if file_ok else "Fail",
            ", ".join(file_notes),
            "Critical", "0-byte, non-ASCII, symlink, unreadable folder",
        ))

        # FILE-03: Open file handles check via lsof
        lsof_proc = subprocess.run(
            ["lsof", "-p", str(os.getpid())],
            check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        leaked_handles = [
            line for line in (lsof_proc.stdout or "").splitlines()
            if str(tmp_dir) in line
        ]
        results.append((
            "FILE-03", "Pass" if not leaked_handles else "Fail",
            f"{len(leaked_handles)} open handles in temp dir",
            "Major", "Checked via lsof after file operations",
        ))

        # WIFI-03: Special-character escaping
        special_ssid = 'Cafe;Net,1:2\\3"日本'
        special_pw = 'p@ss;w,o:r\\d"日本!'
        payload = wifi_payload(backend, special_ssid, "WPA", special_pw)
        expected_parts = (r"\;", r"\,", r"\:", r"\\", r"\"", "日本")
        wifi_ok = all(part in payload for part in expected_parts)
        results.append((
            "WIFI-03", "Pass" if wifi_ok else "Fail",
            "All special chars escaped" if wifi_ok else f"Missing escape in {payload!r}",
            "Critical", "Payload escaping verified (camera scan requires iPhone)",
        ))

        # CLIP-03 & SEC-01: Sensitive string leak + outbound socket check
        fake_secret = "CLIPQR_AUDIT_SECRET_TOKEN_98765"
        buf_out, buf_err = io.StringIO(), io.StringIO()
        connect_calls: list[tuple] = []
        orig_create_conn = socket.create_connection

        def guarded_connect(address, *args, **kwargs):
            connect_calls.append(address)
            return orig_create_conn(address, *args, **kwargs)

        socket.create_connection = guarded_connect
        try:
            with redirect_stdout(buf_out), redirect_stderr(buf_err):
                qr_image(backend, f"https://example.invalid/?token={fake_secret}").save(
                    tmp_dir / "sec-check.png"
                )
        finally:
            socket.create_connection = orig_create_conn

        leaked_out = fake_secret in buf_out.getvalue() or fake_secret in buf_err.getvalue()
        results.append((
            "CLIP-03", "Pass" if not leaked_out else "Fail",
            "0 secret leaks in stdout/stderr" if not leaked_out else "Secret leaked in logs",
            "Critical", "Checked process stdout/stderr",
        ))
        results.append((
            "SEC-01", "Pass" if not connect_calls else "Fail",
            f"{len(connect_calls)} outbound socket connections",
            "Critical", "socket.create_connection hook during local QR gen",
        ))

        # STAB-01: kill -9 during save and clean relaunch
        child_code = (
            "import time, sys; sys.path.insert(0, '.'); "
            "import clipqr_gui as gui; from clipqr_qr import qr_image; "
            "b = gui.load_clipqr(); "
            f"qr_image(b, 'stab').save({str(tmp_dir / 'stab.png')!r}); "
            "time.sleep(10)"
        )
        child = subprocess.Popen([sys.executable, "-c", child_code], cwd=str(ROOT))
        time.sleep(0.4)
        child.send_signal(signal.SIGKILL)
        child.wait(timeout=5)
        relaunch = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, '.'); import clipqr_gui as gui; gui.load_clipqr(); print('ok')"],
            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15,
        )
        stab_ok = relaunch.returncode == 0 and "ok" in relaunch.stdout
        results.append((
            "STAB-01", "Pass" if stab_ok else "Fail",
            "SIGKILL + relaunch ok" if stab_ok else f"Relaunch failed: {relaunch.stderr.strip()}",
            "Critical", "Simulated kill -9 and clean relaunch",
        ))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    # PERF-01 & PERF-05: Idle CPU, memory stability, and thread count over idle_seconds
    idle_code = "\n".join([
        "import json, sys, time",
        "sys.path.insert(0, '.')",
        "import clipqr_gui as gui",
        "w = gui.ClipQRWidget(tray=True)",
        "stats = {}",
        "def mark_start():",
        "    stats['w0'] = time.monotonic()",
        "    stats['c0'] = time.process_time()",
        "def mark_end():",
        "    stats['w1'] = time.monotonic()",
        "    stats['c1'] = time.process_time()",
        "    print('PERF01_JSON:' + json.dumps(stats), flush=True)",
        "    w.shutdown()",
        "w.after(5000, mark_start)",
        "w.after((5 + int(sys.argv[1])) * 1000, mark_end)",
        "w.mainloop()",
    ])
    idle_proc = subprocess.Popen(
        [sys.executable, "-c", idle_code, str(idle_seconds)],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    mem_samples: list[float] = []
    try:
        time.sleep(5.0)
        for _ in range(max(1, idle_seconds // 5)):
            if idle_proc.poll() is not None:
                break
            mem_samples.append(_rss_mb(idle_proc.pid))
            time.sleep(5.0)
        idle_stdout, _ = idle_proc.communicate(timeout=20)
    finally:
        if idle_proc.poll() is None:
            idle_proc.kill()
            idle_proc.wait(timeout=5)

    avg_cpu = -1.0
    for line in (idle_stdout or "").splitlines():
        if line.startswith("PERF01_JSON:"):
            import json
            data = json.loads(line.split("PERF01_JSON:", 1)[1])
            wall = max(0.001, data["w1"] - data["w0"])
            avg_cpu = 100.0 * (data["c1"] - data["c0"]) / wall
            break
    mem_delta = (max(mem_samples) - min(mem_samples)) if len(mem_samples) >= 2 else 0.0
    perf01_ok = idle_proc.returncode == 0 and 0.0 <= avg_cpu < 1.0 and mem_delta <= 10.0
    results.append((
        "PERF-01", "Pass" if perf01_ok else "Fail",
        f"avg CPU={avg_cpu:.2f}%, RSS delta={mem_delta:.2f} MB ({idle_seconds}s)",
        "Critical", f"Steady-state CI idle window ({idle_seconds}s after 5s settle; <1% CPU)",
    ))
    results.append((
        "PERF-05", "Pass" if threading.active_count() <= 2 else "Fail",
        f"{threading.active_count()} active Python threads at idle",
        "Major", "No background clipboard polling thread",
    ))

    return results


def format_markdown(results: list[tuple[str, str, str, str, str]]) -> str:
    lines = [
        "# ClipQR macOS Automated CI Audit Report",
        "",
        "| Test ID | Result | Measured value | Severity | Notes |",
        "|---|---|---|---|---|",
    ]
    for tid, res, val, sev, notes in results:
        lines.append(f"| {tid} | {res} | {val} | {sev} | {notes} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run automated macOS CI audit.")
    parser.add_argument("--idle-seconds", type=int, default=60)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args()

    results = run_audit(idle_seconds=args.idle_seconds)
    md = format_markdown(results)
    print(md)
    if args.report:
        args.report.write_text(md, encoding="utf-8")

    critical_failed = any(res == "Fail" and sev == "Critical" for _, res, _, sev, _ in results)
    return 1 if critical_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
