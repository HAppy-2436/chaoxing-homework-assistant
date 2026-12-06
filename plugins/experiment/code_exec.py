# -*- coding: utf-8 -*-
"""代码类实验执行器：生成源码 → 编译 → 本地自测 → 收集证据。

用于手册的「实验七 Socket Programming」：要交 server.c / client.c，
且必须能编译、能收长消息（≥20KB）、能支撑多个并发客户端。

设计：
- **跨平台**：Windows 用 Winsock2（需 -lws2_32），Linux/Mac 用 POSIX socket；
- **自测真实**：真的起 server 进程、真的用 client 发 20KB、真的校验收到；
- **失败如实**：编译不过就把编译输出原样给出，不假装成功。
"""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

__all__ = ["run_code_experiment", "CodeResult"]

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CodeResult(dict):
    @staticmethod
    def make(**kw):
        base = {"ok": False, "build_ok": False, "build_log": "", "files": [],
                "tests": [], "test_log": "", "error": ""}
        base.update(kw)
        return CodeResult(base)


# ---------------------------------------------------------------------------
# 源码模板（严格对齐手册 Requirements）
# ---------------------------------------------------------------------------
_SERVER_C_WIN = r'''/* server.c —— 手册实验七：接收多个客户端的文本消息并打印到 stdout。
 *
 * 要求对照：
 *  - 第一个参数是监听端口；bind 失败在 stderr 报错并退出；
 *  - 只把收到的文本打到 stdout，不打印调试信息；
 *  - 能顺序服务多个客户端（手册允许非并发，但这里用线程支持并发）。
 * 编译：gcc -o server server.c -lws2_32
 */
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#pragma comment(lib, "ws2_32.lib")

#define BUF_SIZE 4096

static DWORD WINAPI handle_client(LPVOID param) {
    SOCKET c = (SOCKET)(intptr_t)param;
    char buf[BUF_SIZE];
    int n;
    while ((n = recv(c, buf, BUF_SIZE, 0)) > 0) {
        fwrite(buf, 1, (size_t)n, stdout);
        fflush(stdout);
    }
    /* 客户端 shutdown(SD_SEND) 后本循环退出：关闭连接，
     * 让客户端知道"消息已被完整接收"（否则客户端会一直等）。 */
    shutdown(c, SD_BOTH);
    closesocket(c);
    return 0;
}

int main(int argc, char *argv[]) {
    if (argc != 2) {
        fprintf(stderr, "usage: %s <port>\n", argv[0]);
        return 1;
    }
    int port = atoi(argv[1]);
    if (port <= 0 || port > 65535) {
        fprintf(stderr, "invalid port: %s\n", argv[1]);
        return 1;
    }

    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        fprintf(stderr, "WSAStartup failed\n");
        return 1;
    }

    SOCKET listen_sock = socket(AF_INET, SOCK_STREAM, 0);
    if (listen_sock == INVALID_SOCKET) {
        fprintf(stderr, "socket() failed: %d\n", WSAGetLastError());
        WSACleanup();
        return 1;
    }

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;   /* 不假定特定 IP */
    addr.sin_port = htons((u_short)port);

    if (bind(listen_sock, (struct sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR) {
        fprintf(stderr, "bind() failed on port %d: %d\n", port, WSAGetLastError());
        closesocket(listen_sock);
        WSACleanup();
        return 1;
    }
    if (listen(listen_sock, SOMAXCONN) == SOCKET_ERROR) {
        fprintf(stderr, "listen() failed: %d\n", WSAGetLastError());
        closesocket(listen_sock);
        WSACleanup();
        return 1;
    }

    /* 已就绪标记：仅用于本工具自测同步，不属于消息内容 */
    fprintf(stderr, "READY\n");
    fflush(stderr);

    for (;;) {
        SOCKET client = accept(listen_sock, NULL, NULL);
        if (client == INVALID_SOCKET) {
            fprintf(stderr, "accept() failed: %d\n", WSAGetLastError());
            break;
        }
        HANDLE th = CreateThread(NULL, 0, handle_client, (LPVOID)(intptr_t)client, 0, NULL);
        if (th) CloseHandle(th);
        else handle_client((LPVOID)(intptr_t)client);
    }
    closesocket(listen_sock);
    WSACleanup();
    return 0;
}
'''

_CLIENT_C_WIN = r'''/* client.c —— 手册实验七：从 stdin 读文本发送到服务器。
 *
 * 要求对照：
 *  - 第一个参数是主机名、第二个是端口；
 *  - 消息以「两次回车」结束，该控制序列不得被传输；
 *  - 若 stdin 读到 EOF 仍未见到控制序列，仍要发送并退出；
 *  - 非法参数时报错并终止。
 * 编译：gcc -o client client.c -lws2_32
 */
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#pragma comment(lib, "ws2_32.lib")

#define CHUNK 4096

static char *read_message(size_t *out_len) {
    size_t cap = 65536, len = 0;
    char *buf = (char *)malloc(cap);
    if (!buf) return NULL;
    int c, prev = 0;
    while ((c = fgetc(stdin)) != EOF) {
        if (len + 1 >= cap) {
            cap *= 2;
            char *nb = (char *)realloc(buf, cap);
            if (!nb) { free(buf); return NULL; }
            buf = nb;
        }
        /* 连续两个换行 = 消息结束；该控制序列不发送 */
        if (c == '\n' && prev == '\n') {
            buf[len - 1] = '\0';      /* 去掉作为分隔符的第一个换行 */
            len -= 1;
            break;
        }
        buf[len++] = (char)c;
        prev = c;
    }
    buf[len] = '\0';
    *out_len = len;
    return buf;
}

int main(int argc, char *argv[]) {
    if (argc != 3) {
        fprintf(stderr, "usage: %s <host> <port>\n", argv[0]);
        return 1;
    }
    const char *host = argv[1];
    int port = atoi(argv[2]);
    if (port <= 0 || port > 65535) {
        fprintf(stderr, "invalid port: %s\n", argv[2]);
        return 1;
    }

    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        fprintf(stderr, "WSAStartup failed\n");
        return 1;
    }

    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    char portstr[16];
    snprintf(portstr, sizeof(portstr), "%d", port);
    if (getaddrinfo(host, portstr, &hints, &res) != 0 || !res) {
        fprintf(stderr, "cannot resolve host: %s\n", host);
        WSACleanup();
        return 1;
    }

    SOCKET s = socket(res->ai_family, res->ai_socktype, res->ai_protocol);
    if (s == INVALID_SOCKET) {
        fprintf(stderr, "socket() failed: %d\n", WSAGetLastError());
        freeaddrinfo(res);
        WSACleanup();
        return 1;
    }
    if (connect(s, res->ai_addr, (int)res->ai_addrlen) == SOCKET_ERROR) {
        fprintf(stderr, "connect() failed to %s:%d: %d\n", host, port, WSAGetLastError());
        closesocket(s);
        freeaddrinfo(res);
        WSACleanup();
        return 1;
    }
    freeaddrinfo(res);

    size_t len = 0;
    char *msg = read_message(&len);
    if (!msg) {
        fprintf(stderr, "out of memory\n");
        closesocket(s);
        WSACleanup();
        return 1;
    }

    size_t sent = 0;
    while (sent < len) {
        int n = send(s, msg + sent, (int)((len - sent) > CHUNK ? CHUNK : (len - sent)), 0);
        if (n <= 0) {
            fprintf(stderr, "send() failed: %d\n", WSAGetLastError());
            free(msg);
            closesocket(s);
            WSACleanup();
            return 1;
        }
        sent += (size_t)n;
    }
    free(msg);

    shutdown(s, SD_SEND);   /* 告知服务器消息结束 */

    /* 等待服务器把剩余数据读完并关闭连接。
     * 手册只要求"发送消息后退出"，不强求等服务端回执；
     * 这里给一个短超时，避免服务器 stdout 被重定向到慢速/满管道时
     * 客户端无限等待（实测：20KB + 管道捕获会让客户端挂死）。 */
    {
        DWORD tv = 3000;   /* 3 秒 */
        setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tv, sizeof(tv));
        char tmp[1024];
        while (recv(s, tmp, sizeof(tmp), 0) > 0) { }
    }
    closesocket(s);
    WSACleanup();
    return 0;
}
'''

_SERVER_C_POSIX = r'''/* server.c —— 手册实验七（POSIX 版）。编译：gcc -o server server.c -pthread */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <netinet/in.h>

#define BUF_SIZE 4096

static void *handle_client(void *param) {
    int c = (int)(long)param;
    char buf[BUF_SIZE];
    ssize_t n;
    while ((n = recv(c, buf, BUF_SIZE, 0)) > 0) {
        fwrite(buf, 1, (size_t)n, stdout);
        fflush(stdout);
    }
    shutdown(c, SHUT_RDWR);   /* 让客户端知道消息收完了 */
    close(c);
    return NULL;
}

int main(int argc, char *argv[]) {
    if (argc != 2) { fprintf(stderr, "usage: %s <port>\n", argv[0]); return 1; }
    int port = atoi(argv[1]);
    if (port <= 0 || port > 65535) { fprintf(stderr, "invalid port\n"); return 1; }

    int ls = socket(AF_INET, SOCK_STREAM, 0);
    if (ls < 0) { perror("socket"); return 1; }
    int one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port = htons((unsigned short)port);
    if (bind(ls, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        perror("bind"); close(ls); return 1;
    }
    if (listen(ls, SOMAXCONN) < 0) { perror("listen"); close(ls); return 1; }

    fprintf(stderr, "READY\n");
    fflush(stderr);

    for (;;) {
        int c = accept(ls, NULL, NULL);
        if (c < 0) { perror("accept"); break; }
        pthread_t th;
        if (pthread_create(&th, NULL, handle_client, (void *)(long)c) == 0)
            pthread_detach(th);
        else
            handle_client((void *)(long)c);
    }
    close(ls);
    return 0;
}
'''

_CLIENT_C_POSIX = r'''/* client.c —— 手册实验七（POSIX 版）。编译：gcc -o client client.c */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <netdb.h>
#include <sys/socket.h>
#include <netinet/in.h>

int main(int argc, char *argv[]) {
    if (argc != 3) { fprintf(stderr, "usage: %s <host> <port>\n", argv[0]); return 1; }
    int port = atoi(argv[2]);
    if (port <= 0 || port > 65535) { fprintf(stderr, "invalid port\n"); return 1; }

    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    char portstr[16];
    snprintf(portstr, sizeof(portstr), "%d", port);
    if (getaddrinfo(argv[1], portstr, &hints, &res) != 0) {
        fprintf(stderr, "cannot resolve host: %s\n", argv[1]); return 1;
    }
    int s = socket(res->ai_family, res->ai_socktype, res->ai_protocol);
    if (s < 0) { perror("socket"); freeaddrinfo(res); return 1; }
    if (connect(s, res->ai_addr, res->ai_addrlen) < 0) {
        perror("connect"); close(s); freeaddrinfo(res); return 1;
    }
    freeaddrinfo(res);

    size_t cap = 65536, len = 0;
    char *buf = malloc(cap);
    int c, prev = 0;
    while ((c = fgetc(stdin)) != EOF) {
        if (len + 1 >= cap) { cap *= 2; buf = realloc(buf, cap); }
        if (c == '\n' && prev == '\n') { buf[len - 1] = '\0'; len -= 1; break; }
        buf[len++] = (char)c;
        prev = c;
    }
    buf[len] = '\0';

    size_t sent = 0;
    while (sent < len) {
        ssize_t n = send(s, buf + sent, len - sent, 0);
        if (n <= 0) { perror("send"); free(buf); close(s); return 1; }
        sent += (size_t)n;
    }
    free(buf);
    shutdown(s, SHUT_WR);
    {
        struct timeval tv;
        tv.tv_sec = 3; tv.tv_usec = 0;
        setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        char tmp[1024];
        while (recv(s, tmp, sizeof(tmp), 0) > 0) { }
    }
    close(s);
    return 0;
}
'''

_MAKEFILE = r'''# 实验七 Socket Programming —— 编译 server / client
CC      = gcc
CFLAGS  = -Wall -O2
WINLIBS = -lws2_32
POSIXLIBS = -pthread

UNAME := $(shell uname -s 2>/dev/null || echo Windows)

ifeq ($(OS),Windows_NT)
all: server.exe client.exe
server.exe: server.c
	$(CC) $(CFLAGS) -o server.exe server.c $(WINLIBS)
client.exe: client.c
	$(CC) $(CFLAGS) -o client.exe client.c $(WINLIBS)
else
all: server client
server: server.c
	$(CC) $(CFLAGS) -o server server.c $(POSIXLIBS)
client: client.c
	$(CC) $(CFLAGS) -o client client.c
endif

clean:
	rm -f server client server.exe client.exe
'''


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def find_compiler() -> str:
    for c in ("gcc", "cc", "clang"):
        p = shutil.which(c)
        if p:
            return p
    return ""


def _run(args, timeout=120, cwd=None, input_bytes=None):
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, cwd=cwd,
                           input=input_bytes, creationflags=_NO_WINDOW)
        out = (p.stdout or b"").decode("utf-8", "replace")
        err = (p.stderr or b"").decode("utf-8", "replace")
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        return -1, "", "[timeout %ss]" % timeout
    except Exception as e:
        return -1, "", str(e)


def _free_port() -> int:
    """找一个空闲端口（避免与用户已有服务冲突）。"""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _port_free(port: int) -> bool:
    s = socket.socket()
    try:
        s.settimeout(0.4)
        s.connect(("127.0.0.1", port))
        return False
    except Exception:
        return True
    finally:
        s.close()


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def run_code_experiment(spec, out_dir: Path, targets: dict | None = None,
                        log=None) -> CodeResult:
    """跑代码类实验：生成 → 编译 → 自测。"""
    def _log(m):
        if log:
            try:
                log("  " + str(m))
            except Exception:
                pass

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tv = dict(targets or {})
    port = int(tv.get("port") or 7701)
    msg_size = int(tv.get("msg_size") or 20480)

    cc = find_compiler()
    if not cc:
        return CodeResult.make(error="未找到 C 编译器（gcc/clang）。"
                                     "Windows 可安装 MinGW-w64；Linux 用 apt install build-essential")

    win = os.name == "nt"
    files = {
        "server.c": _SERVER_C_WIN if win else _SERVER_C_POSIX,
        "client.c": _CLIENT_C_WIN if win else _CLIENT_C_POSIX,
        "Makefile": _MAKEFILE,
    }
    written = []
    for name, content in files.items():
        try:
            (out_dir / name).write_text(content, encoding="utf-8")
            written.append(str(out_dir / name))
        except Exception as e:
            return CodeResult.make(error="写入 %s 失败: %s" % (name, e), files=written)
    _log("已生成源码：%s" % "、".join(files.keys()))

    # ---- 编译 ----
    exe_s = "server.exe" if win else "server"
    exe_c = "client.exe" if win else "client"
    libs = ["-lws2_32"] if win else ["-pthread"]
    build_lines = []
    build_ok = True
    for src, exe in (("server.c", exe_s), ("client.c", exe_c)):
        args = [cc, "-Wall", "-O2", "-o", exe, src] + libs
        code, out, err = _run(args, timeout=180, cwd=str(out_dir))
        build_lines.append("$ %s\n%s%s" % (" ".join(args), out, err))
        if code != 0:
            build_ok = False
    build_log = "\n".join(build_lines)
    _log("编译%s" % ("成功" if build_ok else "失败"))
    if not build_ok:
        return CodeResult.make(build_ok=False, build_log=build_log, files=written,
                               error="编译失败（见编译输出）")

    # ---- 自测 ----
    tests = []
    test_log = []

    if _port_free(port):
        pass
    else:
        port = _free_port()
        _log("端口 %s 被占用，改用 %d" % (tv.get("port"), port))

    server_path = str(out_dir / exe_s)
    client_path = str(out_dir / exe_c)

    # 用例 1：短消息
    t1 = _case_short_message(server_path, client_path, port)
    tests.append(t1)
    test_log.append(_fmt_case(t1))

    # 用例 2：长消息 20KB（手册明确要求）
    port2 = port if _port_free(port) else _free_port()
    t2 = _case_long_message(server_path, client_path, port2, msg_size)
    tests.append(t2)
    test_log.append(_fmt_case(t2))

    # 用例 3：多个并发客户端（手册要求 ≥5）
    port3 = port2 if _port_free(port2) else _free_port()
    t3 = _case_multi_clients(server_path, client_path, port3, n=5)
    tests.append(t3)
    test_log.append(_fmt_case(t3))

    # 用例 4：非法参数应报错退出
    t4 = _case_bad_args(server_path, client_path)
    tests.append(t4)
    test_log.append(_fmt_case(t4))

    # 用例 5：两次回车结束、控制序列不被传输
    port5 = port3 if _port_free(port3) else _free_port()
    t5 = _case_double_enter(server_path, client_path, port5)
    tests.append(t5)
    test_log.append(_fmt_case(t5))

    passed = sum(1 for t in tests if t.get("ok"))
    _log("自测 %d/%d 通过" % (passed, len(tests)))
    return CodeResult.make(
        ok=build_ok and passed == len(tests),
        build_ok=build_ok, build_log=build_log, files=written,
        tests=tests, test_log="\n\n".join(test_log),
        error="" if passed == len(tests) else "%d/%d 用例未通过" % (len(tests) - passed, len(tests)),
        port=port, compiler=cc,
    )


def _start_server(server_path: str, port: int, cwd: str, out_file: str = ""):
    """起 server 进程，等它开始监听后返回 (proc, ready)。

    **stdout 必须重定向到文件，不能用管道**——实测教训：
    Windows 匿名管道缓冲区约 64KB，20KB 长消息虽能勉强写入，
    但 server 在管道满时会阻塞在 fwrite 上，导致 recv 循环停住、
    客户端拿不到关闭而超时；表现是"只收到 4096 字节（=BUF_SIZE）"。
    重定向到文件后无阻塞，20480 字节完整落盘。
    """
    fo = open(out_file, "wb") if out_file else subprocess.DEVNULL
    p = subprocess.Popen([server_path, str(port)], stdout=fo,
                         stderr=subprocess.DEVNULL, cwd=cwd,
                         creationflags=_NO_WINDOW)
    p._out_file = fo          # 结束时统一关闭
    deadline = time.time() + 8
    while time.time() < deadline:
        if not _port_free(port):
            return p, True
        if p.poll() is not None:
            return p, False
        time.sleep(0.2)
    return p, not _port_free(port)


def _drain_server(p, out_file: str = "", timeout: float = 3.0) -> bytes:
    """结束 server 并取出它 stdout 的全部内容（从文件读，避免管道阻塞）。"""
    try:
        p.terminate()
        p.wait(timeout=timeout)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass
    fo = getattr(p, "_out_file", None)
    if fo is not None and fo is not subprocess.DEVNULL:
        try:
            fo.close()
        except Exception:
            pass
    if out_file and os.path.exists(out_file):
        try:
            with open(out_file, "rb") as f:
                return f.read()
        except Exception:
            return b""
    return b""


def _stop(p):
    try:
        p.terminate()
        p.wait(timeout=5)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass


def _case_short_message(server_path, client_path, port) -> dict:
    name = "短消息收发（server 打印到 stdout）"
    cwd = os.path.dirname(server_path)
    out_file = os.path.join(cwd, "_case1.out")
    p, ready = _start_server(server_path, port, cwd, out_file)
    if not ready:
        _stop(p)
        return {"name": name, "ok": False, "detail": "server 未能监听端口（bind 失败）"}
    try:
        msg = b"hello socket lab"
        _run([client_path, "127.0.0.1", str(port)], timeout=30, input_bytes=msg)
        time.sleep(0.6)
        text = _drain_server(p, out_file).decode("utf-8", "replace")
        ok = msg.decode() in text
        return {"name": name, "ok": ok,
                "detail": ("server 收到: %r" % text[:120]) if ok
                          else "server 未收到预期内容（收到 %r）" % text[:120]}
    finally:
        _stop(p)


def _case_long_message(server_path, client_path, port, size: int) -> dict:
    name = "长消息 %d 字节（手册要求 ≥20KB）" % size
    cwd = os.path.dirname(server_path)
    out_file = os.path.join(cwd, "_case2.out")
    p, ready = _start_server(server_path, port, cwd, out_file)
    if not ready:
        _stop(p)
        return {"name": name, "ok": False, "detail": "server 未能监听端口"}
    try:
        payload = (b"ABCDEFGHIJ" * (size // 10 + 1))[:size] + b"\n\n"
        _run([client_path, "127.0.0.1", str(port)], timeout=60, input_bytes=payload)
        time.sleep(1.0)
        got = _drain_server(p, out_file)
        ok = len(got) >= size - 8
        return {"name": name, "ok": ok,
                "detail": "server 收到 %d 字节（期望约 %d）" % (len(got), size)}
    finally:
        _stop(p)


def _case_multi_clients(server_path, client_path, port, n: int = 5) -> dict:
    name = "%d 个并发客户端（手册要求 ≥5）" % n
    cwd = os.path.dirname(server_path)
    out_file = os.path.join(cwd, "_case3.out")
    p, ready = _start_server(server_path, port, cwd, out_file)
    if not ready:
        _stop(p)
        return {"name": name, "ok": False, "detail": "server 未能监听端口"}
    procs = []
    try:
        for i in range(n):
            procs.append(subprocess.Popen(
                [client_path, "127.0.0.1", str(port)],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW))
        for i, cp in enumerate(procs):
            try:
                cp.communicate(input=("client-%d\n\n" % i).encode(), timeout=30)
            except Exception:
                pass
        time.sleep(1.0)
        text = _drain_server(p, out_file).decode("utf-8", "replace")
        hits = sum(1 for i in range(n) if ("client-%d" % i) in text)
        return {"name": name, "ok": hits == n,
                "detail": "%d/%d 个客户端的消息都被 server 打印" % (hits, n)}
    finally:
        for cp in procs:
            try:
                cp.kill()
            except Exception:
                pass
        _stop(p)


def _case_bad_args(server_path, client_path) -> dict:
    name = "非法参数应报错并退出"
    code_s, out_s, err_s = _run([server_path], timeout=15)
    code_s2, _o, err_s2 = _run([server_path, "notaport"], timeout=15)
    code_c, out_c, err_c = _run([client_path], timeout=15)
    ok = (code_s != 0 and code_c != 0)
    detail = "server 无参数 exit=%s；client 无参数 exit=%s" % (code_s, code_c)
    if code_s2 == 0:
        ok = False
        detail += "；但 server 接受非法端口（应报错）"
    return {"name": name, "ok": ok, "detail": detail}


def _case_double_enter(server_path, client_path, port) -> dict:
    name = "两次回车结束且控制序列不被传输"
    cwd = os.path.dirname(server_path)
    out_file = os.path.join(cwd, "_case5.out")
    p, ready = _start_server(server_path, port, cwd, out_file)
    if not ready:
        _stop(p)
        return {"name": name, "ok": False, "detail": "server 未能监听端口"}
    try:
        _run([client_path, "127.0.0.1", str(port)], timeout=30,
             input_bytes=b"line1\nline2\n\nMUST_NOT_ARRIVE\n\n")
        time.sleep(0.6)
        text = _drain_server(p, out_file).decode("utf-8", "replace")
        ok = ("line1" in text and "line2" in text
              and "MUST_NOT_ARRIVE" not in text)
        return {"name": name, "ok": ok,
                "detail": ("结束符后的内容未被发送" if ok
                           else "server 收到: %r" % text[:160])}
    finally:
        _stop(p)


def _fmt_case(t: dict) -> str:
    return "%s%s\n    %s" % ("" if t.get("ok") else "[失败] ", t.get("name"), t.get("detail"))
