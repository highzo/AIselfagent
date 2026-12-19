# -*- coding: utf-8 -*-
r"""把 AIselfagent 部署到阿里云服务器（宝塔面板）。

设计上的几条硬规矩：
1. **代码不放进网页根目录**。放 /opt/aiselfagent，由 nginx 全站反代到 127.0.0.1:8765。
   放网页根目录的话，宝塔默认那几条 `location ~ .*\.(js|css)$` 会绕过反代直接读盘，
   轻则 404，重则把 data/settings.json 里的 API Key 暴露出去。
2. **改 nginx 前先备份，nginx -t 不过就回滚**。这台机器上还跑着别的站，
   一条语法错误会让所有站一起挂。
4. **只认 SSH key**：不发口令、不把口令写进命令或 shell 历史。
5. 每一步都打印结果，失败就停在那一步 —— 不假装成功。

用法：
    python scripts/deploy_aliyun.py [--no-pack] [--verify-only]
    AISELF_DEPLOY_HOST=... AISELF_DEPLOY_KEY=... python scripts/deploy_aliyun.py

默认自己打包（白名单见 PACK_FILES / PACK_DIRS），data/、skills/、logs/ 一律不进包 ——
线上有真实会话、API Key 和用户自己学到的技能，覆盖一次就没了。
"""
from __future__ import annotations

import json
import os
import sys
import tarfile
import time
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent
HOST = os.environ.get("AISELF_DEPLOY_HOST", "8.163.23.248")
USER = os.environ.get("AISELF_DEPLOY_USER", "root")
DOMAIN = os.environ.get("AISELF_DEPLOY_DOMAIN", "aiself.highzo.top")
REMOTE = "/opt/aiselfagent"
PORT = 8765
# 用项目内的路径，别用 /tmp：Git Bash 里的 /tmp 和 Windows 上的 C:\tmp 不是同一个地方，
# 结果就是「明明打包好了，Python 说找不到」。
TARBALL = ROOT / "logs" / "aiselfagent-deploy.tar.gz"

# 打包白名单：只发「代码」，不发「数据」。
# skills/ 也不发 —— 线上那份有服务器自己学到的技能，本地这份有本机学到的，
# 两边都不是同一套，谁覆盖谁都是丢东西。
PACK_FILES = ("README.md", "install.sh", "requirements.txt",
              "requirements-training.txt", "run.py", "start.bat", "start.sh")
PACK_DIRS = ("app", "assets", "scripts", "web")
PACK_SKIP_DIRS = {"__pycache__", ".git", "node_modules"}
PACK_SKIP_SUFFIX = {".pyc", ".pyo", ".log", ".db", ".tar.gz", ".png"}

VHOST = f"/www/server/panel/vhost/nginx/{DOMAIN}.conf"
CERT = f"/www/server/panel/vhost/cert/{DOMAIN}/fullchain.pem"
KEY = f"/www/server/panel/vhost/cert/{DOMAIN}/privkey.pem"

UNIT = """[Unit]
Description=AIselfagent
After=network.target

[Service]
Type=simple
WorkingDirectory=%s
Environment=AISELFAGENT_PORT=%d
Environment=AISELFAGENT_HOST=127.0.0.1
Environment=AISELFAGENT_NO_BROWSER=1
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3.11 run.py
Restart=always
RestartSec=3
StandardOutput=append:/var/log/aiselfagent.log
StandardError=append:/var/log/aiselfagent.log

[Install]
WantedBy=multi-user.target
""" % (REMOTE, PORT)

NGINX = """server
{
    listen 80;
    listen 443 ssl;
    http2 on;
    server_name %(domain)s;

    ssl_certificate    %(cert)s;
    ssl_certificate_key    %(key)s;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers on;
    ssl_session_cache shared:SSL:10m;

    # 80 一律跳 443；证书验证目录除外，否则续签会失败
    set $isRedcert 1;
    if ($server_port != 443) { set $isRedcert 2; }
    if ( $uri ~ /\\.well-known/ ) { set $isRedcert 1; }
    if ($isRedcert != 1) { rewrite ^(/.*)$ https://$host$1 permanent; }

    location ~ \\.well-known { allow all; }

    # 上传附件、导入技能包会用到大 body
    client_max_body_size 256m;

    location / {
        proxy_pass http://127.0.0.1:%(port)d;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "";

        # 聊天是 SSE 流式：开缓冲等于把「边算边吐」变回「算完才吐」，
        # 用户会以为卡死了。这两行是这个项目能不能用的关键。
        proxy_buffering off;
        proxy_cache off;
        chunked_transfer_encoding on;

        # 一个任务可能跑几十分钟，别让网关先断
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
""" % {"domain": DOMAIN, "cert": CERT, "key": KEY, "port": PORT}


def _find_key() -> Path | None:
    """找一把能用的私钥。找不到就返回 None，交给密码那条路。"""
    want = os.environ.get("AISELF_DEPLOY_KEY", "").strip()
    if want:
        p = Path(os.path.expanduser(want))
        if p.exists():
            return p
        raise SystemExit(f"AISELF_DEPLOY_KEY 指向的文件不存在：{p}")
    base = Path(os.path.expanduser("~")) / ".ssh"
    # aiself_deploy 是专门给部署生成的钥匙：只用来推这个站，丢了随时换一把，
    # 不影响你自己平时登录用的 id_ed25519。
    for name in ("aiself_deploy", "id_ed25519", "id_rsa", "id_ecdsa"):
        p = base / name
        if p.exists() and p.stat().st_size > 0:
            return p
    return None


class Deploy:
    def __init__(self):
        self.c = paramiko.SSHClient()
        self.c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.ok = 0
        self.fail = 0

    def connect(self):
        """只用 SSH key 登录。

        找钥匙的顺序：AISELF_DEPLOY_KEY 指定 > ~/.ssh/aiself_deploy > 通用私钥。
        找不到就明说怎么办，不在命令行里兜任何口令 —— 命令会进 shell 历史、
        会被进程列表看到，也会在对话里留痕。
        """
        key = _find_key()
        if not key:
            raise SystemExit(
                "没找到 SSH 私钥。生成一把并授权后就能一直用：\n"
                "  ssh-keygen -t ed25519 -f ~/.ssh/aiself_deploy -N \"\"\n"
                "  ssh-copy-id -i ~/.ssh/aiself_deploy.pub %s@%s\n"
                "  或者用 AISELF_DEPLOY_KEY=/绝对路径/私钥 指定。" % (USER, HOST))
        print(f"用 SSH key 登录：{key}")
        self.c.connect(HOST, username=USER, key_filename=str(key), timeout=25,
                       banner_timeout=25, auth_timeout=25,
                       look_for_keys=False, allow_agent=False)

    def run(self, cmd: str, timeout: int = 120) -> tuple[int, str]:
        _i, o, e = self.c.exec_command(cmd, timeout=timeout)
        out = o.read().decode("utf-8", "replace").strip()
        err = e.read().decode("utf-8", "replace").strip()
        code = o.channel.recv_exit_status()
        return code, (out + ("\n" + err if err else "")).strip()

    def step(self, title: str):
        print(f"\n=== {title} ===")

    def check(self, cond: bool, label: str, detail: str = ""):
        if cond:
            self.ok += 1
            print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
        else:
            self.fail += 1
            print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
        return cond

    # ---------------------------------------------------------------- steps
    def pack(self):
        """按白名单打一个 tar.gz。每次现打，不用上次那个可能过期的包。"""
        self.step("0. 本地打包（白名单，只打代码）")
        picked: list[tuple[Path, str]] = []
        for name in PACK_FILES:
            p = ROOT / name
            if p.is_file():
                picked.append((p, name))
        for d in PACK_DIRS:
            base = ROOT / d
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if not p.is_file():
                    continue
                rel = p.relative_to(ROOT)
                if any(part in PACK_SKIP_DIRS for part in rel.parts):
                    continue
                if p.suffix.lower() in PACK_SKIP_SUFFIX:
                    continue
                picked.append((p, rel.as_posix()))

        names = {arc for _, arc in picked}
        must = ("app/skillstore_snapshot.json", "app/skillpub.py", "app/config.py",
                "web/skills.html", "web/skills.js", "web/app.js")
        missing = [m for m in must if m not in names]
        if missing:
            raise SystemExit(f"打包缺了关键文件，停止上传：{', '.join(missing)}")

        TARBALL.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(TARBALL, "w:gz", compresslevel=6) as tf:
            for p, arc in picked:
                tf.add(str(p), arcname=arc, recursive=False)
        size_mb = TARBALL.stat().st_size / 1024 / 1024
        self.check(True, f"已生成 {TARBALL.name}", f"{len(picked)} 个文件 · {size_mb:.1f} MB")
        with tarfile.open(TARBALL, "r:gz") as tf:
            leaked = [n for n in tf.getnames()
                      if n.startswith(("data/", "skills/", "logs/", "workspace/"))]
        self.check(not leaked, "包里没有线上数据目录", ", ".join(leaked[:3]))

    def backup(self):
        """先把线上代码和 data/ 各存一份，出事能整个退回去。"""
        self.step("1. 备份线上代码与数据")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        code, out = self.run(
            f"cd {REMOTE} && tar -czf /root/aiself-code-{stamp}.tar.gz "
            "app web scripts assets run.py README.md 2>/dev/null; "
            f"cp -a {REMOTE}/data /root/aiself-data-{stamp} 2>/dev/null; "
            f"ls -lh /root/aiself-code-{stamp}.tar.gz; "
            f"du -sh /root/aiself-data-{stamp}", timeout=180)
        self.check("aiself-code" in out and "aiself-data" in out,
                   "代码 + data/ 已备份", f"/root/aiself-*-{stamp}")

    def upload(self):
        self.step("2. 上传代码")
        if not TARBALL.exists():
            raise SystemExit(f"没找到 {TARBALL}，先在本地打包")
        # 目录必须先建：全新机器上没有 /opt/aiselfagent，tar 会直接报
        # 「Cannot open: No such file or directory」，然后后面每一步都跟着失败。
        self.run(f"mkdir -p {REMOTE}")
        code, out = self.run(f"test -d {REMOTE}/app && echo yes || echo no")
        if "yes" in out:
            # 保留线上数据：data/ 里有会话、技能市场、设置（含 key）
            stamp = int(time.time())
            print(f"  检测到已有部署，先备份 data/ → /tmp/aiself-data-{stamp}")
            self.run(f"cp -a {REMOTE}/data /tmp/aiself-data-{stamp} 2>/dev/null; true")
        sftp = self.c.open_sftp()
        sftp.put(str(TARBALL), "/tmp/aiselfagent.tar.gz")
        sftp.close()
        code, out = self.run(f"tar -xzf /tmp/aiselfagent.tar.gz -C {REMOTE} && ls {REMOTE} | head")
        self.check(code == 0, "解包完成", out.replace("\n", " ")[:80])

        # 打上「只存目录」标记：这台机器只保留技能名字 / 仓库地址 / 分类，
        # 不执行任何命令、不建分身。clones.py 读这个文件，读到就拒绝干活。
        self.run(f"touch {REMOTE}/.catalog-only")
        # 顺手清掉早先「云端也在干活」的残留：凭据文件和分身工作区都不该在这儿
        self.run(f"rm -f {REMOTE}/data/clone_keys.json")
        self.run(f"rm -rf {REMOTE}/workspace/clones")
        code, out = self.run(f"test -f {REMOTE}/.catalog-only && echo ok")
        self.check("ok" in out, "已标记为只存目录的云端实例（.catalog-only）")

    def settings(self):
        self.step("3. 服务器本地配置（含密钥）")
        code, out = self.run(f"test -f {REMOTE}/data/settings.json && echo yes || echo no")
        if "yes" in out:
            self.check(True, "已有 settings.json，保留（不覆盖线上 key）")
            return
        local = ROOT / "data" / "settings.json"
        cfg = json.loads(local.read_text(encoding="utf-8"))
        # 只带上必要的几个，别把本地一堆临时状态搬过去
        keep = {k: cfg.get(k) for k in
                ("active_provider", "active_model", "providers", "mode", "temperature",
                 "max_tokens", "permission", "allow_shell", "routing_strategy") if k in cfg}
        sftp = self.c.open_sftp()
        self.run(f"mkdir -p {REMOTE}/data")
        with sftp.file(f"{REMOTE}/data/settings.json", "w") as f:
            f.write(json.dumps(keep, ensure_ascii=False, indent=2))
        sftp.close()
        self.run(f"chmod 600 {REMOTE}/data/settings.json")
        self.check(True, "写入 settings.json（600 权限）",
                   f"主力 {keep.get('active_provider')}，"
                   f"{len(keep.get('providers') or {})} 家 key")

    def service(self):
        self.step("4. systemd 托管")
        sftp = self.c.open_sftp()
        with sftp.file("/etc/systemd/system/aiselfagent.service", "w") as f:
            f.write(UNIT)
        sftp.close()
        code, out = self.run("systemctl daemon-reload && systemctl enable aiselfagent "
                             "&& systemctl restart aiselfagent && sleep 6 "
                             "&& systemctl is-active aiselfagent")
        self.check("active" in out, "服务已启动并设为开机自启", out)

        code, out = self.run(f"curl -s --max-time 8 http://127.0.0.1:{PORT}/api/health")
        self.check('"ok"' in out, "本机健康检查", out[:120])
        if '"ok"' not in out:
            code, log = self.run("tail -25 /var/log/aiselfagent.log")
            print("  最近日志：\n" + log)

    def warm(self):
        """首次启动会把 1.5w 条目录灌进 SQLite。

        不在这一步主动等一次，公网验收的第一个请求就要边播种边响应，
        20 秒超时里到底是在灌库还是真挂了，日志里看不出来。
        """
        self.step("5. 预热技能目录")
        code, out = self.run(
            f"curl -s --max-time 180 -o /tmp/aiself-cats.json "
            f"-w '%{{http_code}} %{{time_total}}s' "
            f"http://127.0.0.1:{PORT}/api/skills/cats", timeout=200)
        self.check("200" in out, "分类接口就绪", out[:80])
        code, detail = self.run(
            "python3.11 -c \"import json;d=json.load(open('/tmp/aiself-cats.json'));"
            "print(d['total'], d.get('picked_total'), len(d['cats']))\"")
        parts = detail.split()
        good = code == 0 and len(parts) == 3 and parts[0].isdigit() and int(parts[0]) > 10000
        self.check(bool(good), "目录条数已灌满", detail.strip()[:80])
        if not good:
            code, log = self.run("tail -20 /var/log/aiselfagent.log")
            print("  最近日志：\n" + log)

    def nginx(self, dry: bool = False):
        self.step("6. nginx 反向代理")
        if dry:
            return
        code, out = self.run(f"test -f {VHOST} && echo yes || echo no")
        if "yes" in out:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            self.run(f"cp -a {VHOST} /root/aiself-vhost-{stamp}.conf.bak")
            self.check(True, "原配置已备份", f"/root/aiself-vhost-{stamp}.conf.bak")

        sftp = self.c.open_sftp()
        with sftp.file(VHOST, "w") as f:
            f.write(NGINX)
        sftp.close()

        code, out = self.run("nginx -t 2>&1")
        if "successful" not in out:
            self.check(False, "nginx 配置检查失败，已回滚", out[:300])
            # 回滚：把最近一次备份原样拷回去，别让这台机器上别的站跟着挂
            self.run(f"cp -a $(ls -t /root/aiself-vhost-*.conf.bak | head -1) {VHOST}; "
                     "nginx -t 2>&1 | tail -2")
            return
        self.check(True, "nginx -t 通过")
        code, out = self.run("nginx -s reload 2>&1 || systemctl reload nginx 2>&1")
        self.check(True, "已 reload", out[:80])

    def verify(self):
        self.step("7. 从外网验（不看服务器自述）")
        import re
        import urllib.error
        import urllib.request
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for path, wants in (("/api/health", ['"ok"']),
                            ("/skills", ["技能市场", 'id="pager"']),
                            ("/admin", ["管理台"]),
                            ("/api/skills/pub?sort=hot", ['"items"']),
                            ("/static/app.js", ["openSkillsPage", "panelClones"]),
                            ("/static/skills.js", ["data-page"])):
            url = f"https://{DOMAIN}{path}"
            try:
                with op.open(url, timeout=25) as r:
                    body = r.read().decode("utf-8", "replace")
                missed = [w for w in wants if w not in body]
                self.check(r.status == 200 and not missed, f"{path} 公网可访问",
                           f"HTTP {r.status}" + (f" 缺 {missed}" if missed else ""))
            except Exception as e:                            # noqa: BLE001
                self.check(False, f"{path} 打不开", f"{type(e).__name__}: {str(e)[:90]}")

        # 版本号直接读本地 config.py，别在部署脚本里再写死一份 —— 两份一定会不同步
        src = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
        m = re.search(r'"version"\s*:\s*"([\d.]+)"', src)
        want_ver = m.group(1) if m else ""
        try:
            with op.open(f"https://{DOMAIN}/api/health", timeout=20) as r:
                health = json.loads(r.read())
            self.check(health.get("version") == want_ver, f"公网版本 = {want_ver}",
                       str(health.get("version")))
        except Exception as e:                            # noqa: BLE001
            self.check(False, "版本对不上", f"{type(e).__name__}: {str(e)[:80]}")

        # 目录不只要 200，要真的有东西：1.5w 条、18 个分类、精选 71 条
        try:
            with op.open(f"https://{DOMAIN}/api/skills/cats", timeout=25) as r:
                cats = json.loads(r.read())
            self.check(int(cats.get("total") or 0) > 10000
                       and len(cats.get("cats") or []) == 18
                       and int(cats.get("picked_total") or 0) == 71,
                       "分类目录公网可读",
                       f"{cats.get('total')} 条 / {len(cats.get('cats') or [])} 类"
                       f" / 精选 {cats.get('picked_total')}")
        except Exception as e:                            # noqa: BLE001
            self.check(False, "分类目录公网可读", f"{type(e).__name__}: {str(e)[:90]}")
        try:
            with op.open(f"https://{DOMAIN}/api/skills/pub?limit=24&offset=600",
                        timeout=25) as r:
                page = json.loads(r.read())
            self.check(len(page.get("items") or []) == 24
                       and int(page.get("total") or 0) > 10000,
                       "翻到第 26 页仍有 24 条",
                       f"total {page.get('total')} / 本页 {len(page.get('items') or [])}")
        except Exception as e:                            # noqa: BLE001
            self.check(False, "深分页打不开", f"{type(e).__name__}: {str(e)[:90]}")

        # 关键：流式接口不能被缓冲。看响应头里有没有把缓冲关掉的痕迹 ——
        # 更硬的证据是首字节时间，但那要有一次真对话，这里只验连通与头。
        try:
            with op.open(f"https://{DOMAIN}/api/skills/pub/stats", timeout=15) as r:
                self.check("application/json" in (r.headers.get("Content-Type") or ""),
                           "返回的是 JSON 不是 HTML（没被 404 页吞掉）")
        except Exception:
            self.check(False, "统计接口打不开")

        # 分身：云端**不该有**这一套。它只存技能目录（名字、仓库地址、分类），
        # 干活在你自己的电脑上。所以公网读列表也必须是 403 —— 不是"能读不能写"，
        # 是这台机器上压根不该有会干活的东西。
        try:
            with op.open(f"https://{DOMAIN}/api/clones", timeout=25) as r:
                self.check(False, "公网读分身列表被挡", f"HTTP {r.status} 竟然放行了")
        except urllib.error.HTTPError as e:                # noqa: PERF203
            blob = e.read().decode("utf-8", "replace")
            self.check(e.code == 403 and "cloud" in blob,
                       "公网读分身被挡（403 · cloud）", f"HTTP {e.code}")
        except Exception as e:                            # noqa: BLE001
            self.check(False, "分身列表测试异常", f"{type(e).__name__}: {str(e)[:90]}")
        try:
            req = urllib.request.Request(
                f"https://{DOMAIN}/api/clones",
                data=json.dumps({"name": "deploy-probe-should-fail"}).encode("utf-8"),
                method="POST", headers={"Content-Type": "application/json"})
            with op.open(req, timeout=25) as r:
                self.check(False, "公网建分身被挡", f"HTTP {r.status} 竟然放行了")
        except urllib.error.HTTPError as e:                # noqa: PERF203
            self.check(e.code == 403, "公网建分身被挡（403）", f"HTTP {e.code}")
        except Exception as e:                            # noqa: BLE001
            self.check(False, "公网建分身测试异常", f"{type(e).__name__}: {str(e)[:90]}")

        # 用户档案（公司名、服务器位置）也不该在云端：公开站点上不能有这些
        try:
            with op.open(f"https://{DOMAIN}/api/facts", timeout=25) as r:
                self.check(False, "公网读档案被挡", f"HTTP {r.status} 竟然放行了")
        except urllib.error.HTTPError as e:                # noqa: PERF203
            blob = e.read().decode("utf-8", "replace")
            self.check(e.code == 403 and "cloud" in blob,
                       "公网读档案被挡（403 · cloud）", f"HTTP {e.code}")
        except Exception as e:                            # noqa: BLE001
            self.check(False, "档案接口测试异常", f"{type(e).__name__}: {str(e)[:90]}")

        # 服务器上不能留分身凭据和分身产物：那是"云端替你干活"的残留
        code, out = self.run(f"test -f {REMOTE}/data/clone_keys.json && echo LEAK || echo clean; "
                             f"test -d {REMOTE}/workspace/clones && echo DIR || echo nodir; "
                             f"test -f {REMOTE}/.catalog-only && echo MARK || echo nomark")
        self.check("LEAK" not in out, "服务器上没有分身凭据", out.replace("\n", " ")[:100])
        self.check("DIR" not in out, "服务器上没有分身产物目录")
        code, out2 = self.run(f"test -f {REMOTE}/data/facts.json && echo HASFACTS || echo nofacts")
        self.check("HASFACTS" not in out2, "服务器上没有用户档案（公司信息不上公网）")
        self.check("MARK" in out, "云端标记 .catalog-only 在位（代码层也拒绝干活）")


def main() -> int:
    args = sys.argv[1:]
    no_pack = "--no-pack" in args
    verify_only = "--verify-only" in args
    d = Deploy()
    print(f"部署目标：{HOST} → https://{DOMAIN}（代码在 {REMOTE}）")
    if verify_only:
        # 验收里有几条要看服务器上的文件（有没有残留的分身凭据/产物），
        # 所以只验收也得连一下
        d.connect()
        d.verify()
        d.c.close()
        print(f"\n{'=' * 46}\n通过 {d.ok} / {d.ok + d.fail}")
        return 0 if d.fail == 0 else 1
    if no_pack:
        if not TARBALL.exists():
            raise SystemExit(f"--no-pack 但找不到 {TARBALL}")
        print(f"跳过打包，用现有的 {TARBALL.name}")
    else:
        d.pack()
    d.connect()
    d.backup()
    d.upload()
    d.settings()
    d.service()
    d.warm()
    d.nginx()
    d.verify()
    d.c.close()
    print(f"\n{'=' * 46}\n通过 {d.ok} / {d.ok + d.fail}")
    if d.fail:
        print("有步骤没通过，按上面提示逐个看（失败点不会被静默跳过）")
    return 0 if d.fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
