import urllib.request
import urllib.parse
import json
import http.cookiejar
import time
import os
import sys

BASE = "http://127.0.0.1:8000"

def encode_multipart(fields, files):
    boundary = "----WebKitFormBoundary" + hex(int(time.time() * 1000))[2:]
    body = bytearray()
    for name, value in fields.items():
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8"))
    for field_name, file_info in files:
        filename, content, content_type = file_info
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field_name}\"; filename=\"{filename}\"\r\nContent-Type: {content_type}\r\n\r\n".encode("utf-8"))
        body.extend(content)
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))
    return body, f"multipart/form-data; boundary={boundary}"

def main():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    # 1. Get CSRF token
    r = opener.open(f"{BASE}/api/csrf")
    csrf_data = json.loads(r.read().decode())
    csrf_token = csrf_data.get("csrf_token")
    print(f"[1] Obtained initial CSRF token: {csrf_token[:12]}...")

    # 2. Register fresh test account
    test_email = f"scantest_{int(time.time())}@example.com"
    reg_body = json.dumps({
        "email": test_email,
        "password": "ScanPassword1!",
        "full_name": "Scan Tester",
        "phone": f"+9198{int(time.time() * 10) % 100000000:08d}"
    }).encode()
    r = opener.open(urllib.request.Request(f"{BASE}/api/auth/register", data=reg_body, headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token}))
    reg_res = json.loads(r.read().decode())
    csrf_token = reg_res.get("csrf_token", csrf_token)
    print(f"[2] Registered and logged in as {test_email}")

    # Find sample images in uploads
    uploads_dir = "uploads"
    images = [f for f in os.listdir(uploads_dir) if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))]
    if not images:
        print("[!] No images found in uploads/ to test with.")
        return

    sample_img_path = os.path.join(uploads_dir, images[0])
    with open(sample_img_path, "rb") as f:
        img_bytes = f.read()
    print(f"[3] Testing with real image: {images[0]} ({len(img_bytes)} bytes)")

    # TEST A: CSRF Hypothesis (Does missing CSRF token cause timeout or 403?)
    print("\n--- TEST A: CSRF HYPOTHESIS ---")
    body, ct = encode_multipart({}, [("files", ("test.jpg", img_bytes, "image/jpeg"))])
    req_no_csrf = urllib.request.Request(f"{BASE}/api/scans/analyze", data=body, headers={"Content-Type": ct})
    t0 = time.time()
    try:
        opener.open(req_no_csrf)
        print("CSRF Test: UNEXPECTED SUCCESS without CSRF header")
    except urllib.error.HTTPError as e:
        dur = time.time() - t0
        err_body = e.read().decode()
        print(f"Result without CSRF header: HTTP Status {e.code} in {dur:.4f}s")
        print(f"Response Body: {err_body}")
        if e.code == 403:
            print("=> CONFIRMED: Missing CSRF token causes immediate HTTP 403 (in <5ms), NOT a timeout!")

    # TEST B: Actual scan with valid CSRF token - measure duration and response shape
    print("\n--- TEST B: REAL SCAN DURATION & RESPONSE SHAPE ---")
    req_with_csrf = urllib.request.Request(f"{BASE}/api/scans/analyze", data=body, headers={"Content-Type": ct, "X-CSRF-Token": csrf_token})
    t0 = time.time()
    try:
        r_scan = opener.open(req_with_csrf)
        scan_dur = time.time() - t0
        resp_data = json.loads(r_scan.read().decode())
        print(f"Result with CSRF header: HTTP Status {r_scan.status} in {scan_dur:.2f}s")
        print(f"Response Shape Keys: {list(resp_data.keys())}")
        print(f"Status Verdict: {resp_data.get('status')}")
        print(f"Trust Score: {resp_data.get('trust_score')}/100")
        print(f"Expiry Date: {resp_data.get('expiry_date')}")
        print(f"MFG Date: {resp_data.get('mfg_date')}")
        print(f"Explanation: {resp_data.get('explanation')}")
        print(f"Score Breakdown: {json.dumps(resp_data.get('score_breakdown', {}), indent=2)}")
        print(f"Verification Stages ({len(resp_data.get('stages', []))} stages):")
        total_stage_ms = 0
        for s in resp_data.get("stages", []):
            ms = s.get("duration_ms", 0)
            total_stage_ms += ms
            print(f"  Stage {s.get('stage')}: {s.get('name')} -> {ms} ms ({s.get('verdict')})")
        print(f"Total pipeline internal duration: {total_stage_ms / 1000:.2f}s (Roundtrip network: {scan_dur:.2f}s)")
    except urllib.error.HTTPError as e:
        scan_dur = time.time() - t0
        print(f"Scan FAILED: HTTP Status {e.code} in {scan_dur:.2f}s\nBody: {e.read().decode()}")

if __name__ == "__main__":
    main()
