# -*- coding: utf-8 -*-
"""SSH 客户端：连远程服务器，在服务器执行实验命令、上传/下载实验文件。

用于"实验类作业在服务器完成"。key 模式复用本地终端的密钥/agent（和 ssh 命令一致），
password 模式用密码登录。纯网络 I/O（paramiko）。

P2-9：known_hosts 指纹（首次信任记录指纹并持久化，后续变更会拒绝）、
keepalive（15s）、run 断线重连一次、sftp finally 关闭。
"""
from __future__ import annotations
from pathlib import Path

KNOWN_HOSTS = Path(__file__).resolve().parent.parent.parent / "data" / "cache" / "known_hosts"


class SSHClient:
    def __init__(self, host: str, port: int = 22, user: str = "root",
                 auth: str = "key", password: str = "", key_filename: str = "",
                 timeout: int = 15):
        self.host = host
        self.port = int(port or 22)
        self.user = user
        self.auth = auth or "key"
        self.password = password or ""
        self.key_filename = key_filename or ""
        self.timeout = int(timeout or 15)
        self._c = None
        self.host_key_fp = ""   # P2-9：主机指纹留痕

    @classmethod
    def from_config(cls, cfg: dict) -> "SSHClient":
        return cls(cfg.get("host", ""), cfg.get("port", 22), cfg.get("user", "root"),
                   cfg.get("auth", "key"), cfg.get("password", ""),
                   cfg.get("key_filename", ""), cfg.get("timeout", 15))

    def _connect(self):
        if self._c is not None:
            return self._c
        import paramiko
        c = paramiko.SSHClient()
        # P2-9：known_hosts 指纹——已信任过的主机校验指纹，变更会报错（防中间人）
        try:
            if KNOWN_HOSTS.exists():
                c.load_host_keys(str(KNOWN_HOSTS))
        except Exception:
            pass
        outer = self

        class _TOFU(paramiko.AutoAddPolicy):
            """首次见到的主机：记录指纹后信任，并持久化 known_hosts。"""

            def missing_host_key(self, client, hostname, key):
                try:
                    outer.host_key_fp = "%s %s" % (key.get_name(),
                                                   key.get_fingerprint().hex())
                except Exception:
                    pass
                ret = super().missing_host_key(client, hostname, key)
                try:
                    KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
                    client.save_host_keys(str(KNOWN_HOSTS))
                except Exception:
                    pass
                return ret

        c.set_missing_host_key_policy(_TOFU())
        kw = dict(hostname=self.host, port=self.port, username=self.user,
                  timeout=self.timeout, banner_timeout=self.timeout,
                  auth_timeout=self.timeout)
        if self.auth == "password" and self.password:
            kw.update(password=self.password, look_for_keys=False, allow_agent=False)
        else:
            if self.key_filename:
                kw.update(key_filename=self.key_filename)
            kw.update(look_for_keys=True, allow_agent=True)
            if self.password:
                kw.update(password=self.password)
        c.connect(**kw)
        try:
            t = c.get_transport()
            if t is not None:
                t.set_keepalive(15)   # P2-9：防长任务被断线
        except Exception:
            pass
        self._c = c
        return c

    def test(self):
        try:
            self._connect()
            msg = "连接成功 " + self.user + "@" + self.host + ":" + str(self.port)
            if self.host_key_fp:
                msg += "（主机指纹 " + self.host_key_fp[:24] + "…）"
            return True, msg
        except Exception as e:
            return False, "连接失败: " + str(e)

    def run(self, cmd: str, timeout: int = 120):
        try:
            return self._exec(cmd, timeout)
        except Exception:
            # P2-9：断线重连一次
            self.close()
            return self._exec(cmd, timeout)

    def _exec(self, cmd: str, timeout: int = 120):
        c = self._connect()
        stdin, stdout, stderr = c.exec_command(cmd, timeout=timeout)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        code = stdout.channel.recv_exit_status()
        return code, out, err

    def upload(self, local_path: str, remote_path: str):
        sftp = self._connect().open_sftp()
        try:
            sftp.put(str(local_path), str(remote_path))
        finally:   # P2-9：sftp finally 关闭
            try:
                sftp.close()
            except Exception:
                pass

    def download(self, remote_path: str, local_path: str):
        sftp = self._connect().open_sftp()
        try:
            sftp.get(str(remote_path), str(local_path))
        finally:   # P2-9：sftp finally 关闭
            try:
                sftp.close()
            except Exception:
                pass

    def close(self):
        try:
            if self._c:
                self._c.close()
        except Exception:
            pass
        self._c = None
