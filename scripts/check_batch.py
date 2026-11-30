"""验证批量队列与取消：不下载完，提交后立即取消。"""
import json
import time
import urllib.request

BASE = "http://127.0.0.1:8000"


def post(path, body, headers=None):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=120).read())


def get(path, headers=None):
    req = urllib.request.Request(BASE + path, headers=headers or {})
    return json.loads(urllib.request.urlopen(req, timeout=60).read())


def delete(path):
    req = urllib.request.Request(BASE + path, method="DELETE")
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


url = "https://www.bilibili.com/video/BV1GJ411x7h7"

# 1) 免费用户批量应被拒绝
try:
    post("/api/batch", {"urls": [url, url], "quality": "360"})
    print("x 免费批量没有被拦住")
except urllib.error.HTTPError as exc:
    print("1) 免费批量 ->", exc.code, json.loads(exc.read())["code"])

# 2) Pro 批量放行
tok = post("/api/redeem", {"code": "MIAO-PRO-2026"})["token"]
h = {"X-Miaoqu-Pro": tok}
data = post("/api/batch", {"urls": [url, url, url], "quality": "360"}, h)
print("2) Pro 批量创建了", len(data["jobs"]), "个任务，失败", len(data["failed"]))
ids = [j["id"] for j in data["jobs"]]

# 3) 立即取消
time.sleep(1.5)
for jid in ids:
    try:
        delete(f"/api/jobs/{jid}")
        print("3) 取消", jid, "ok")
    except urllib.error.HTTPError as exc:
        print("3) 取消", jid, "->", exc.code)

time.sleep(2.5)
for jid in ids:
    print("   最终状态", jid, get(f"/api/jobs/{jid}")["job"]["status"])
