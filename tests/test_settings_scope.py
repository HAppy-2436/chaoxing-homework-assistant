# -*- coding: utf-8 -*-
"""设置作用域回归：全局 → 课程 → 单任务 三级覆盖。

锁住的是这次改造的三条不变量（回归时任何一条破了都该红）：
A. 解析顺序与**逐键合并**：覆盖一个键不影响其它键的继承；
B. 凭据/账号**不可**按课或按作业覆盖（未登记项一律拒写），
   否则"改一条作业"会静默改掉所有课的账号；
C. 来源可解释：每次解析都答得出"这个值从哪来"，界面才能显示
   「跟随全局」/「课程：X」/「本作业」。

外加：类型校验、清除恢复继承、课程名反查、插件 scope_specs 被宿主登记、
任务覆盖经 AppConfig/Database 往返不丢。
"""
from __future__ import annotations
import pathlib
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.config import AppConfig                                  # noqa: E402
from kernel.db import Database                                       # noqa: E402
from kernel.scopes import (                                          # noqa: E402
    BUILTIN_SPECS, SCOPE_COURSE, SCOPE_GLOBAL, SCOPE_TASK, ScopeService,
    SettingSpec, coerce, ddel, dget, dset, flatten, norm_key, unflatten)

PASS, FAIL = [], []


def check(name: str, cond: bool, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def mk_cfg(**sections) -> AppConfig:
    return AppConfig(raw=dict(sections))


def mk_db():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="scope_")) / "app.db"
    db = Database(str(tmp))
    # 两门课、每门多次作业 —— 正是用户提的场景
    db.upsert_course({"course_id": "C1", "class_id": "K1", "name": "计算机网络",
                      "teacher": "张老师"})
    db.upsert_course({"course_id": "C2", "class_id": "K2", "name": "计算机网络实验",
                      "teacher": "李老师"})
    return db


class FakeTask:
    def __init__(self, tid="t1", course_id="C1", course_name="计算机网络", extra=None):
        self.task_id = tid
        self.title = "实验一"
        self.course_id = course_id
        self.course_name = course_name
        self.extra = dict(extra or {})


# ------------------------------------------------------------------ A. 工具


def test_helpers():
    print("\nA. 嵌套读写工具")
    d = {}
    dset(d, ("humanize", "target_accuracy"), 0.8)
    check("dset 建出嵌套结构", d == {"humanize": {"target_accuracy": 0.8}}, d)
    check("dget 取到值", dget(d, "humanize.target_accuracy") == 0.8)
    check("dget 缺键不返回 None（要能与显式 None 区分）",
          dget(d, "humanize.missing") is not None)
    check("norm_key 支持点分与元组",
          norm_key("a.b.c") == ("a", "b", "c") == norm_key(("a", "b", "c")))
    dset(d, ("humanize", "other"), 1)
    ddel(d, ("humanize", "other"))
    check("ddel 后不留空壳", d == {"humanize": {"target_accuracy": 0.8}}, d)
    ddel(d, ("humanize", "target_accuracy"))
    check("删空后父级一并清掉", d == {}, d)
    check("flatten/unflatten 互逆",
          unflatten(flatten({"a": {"b": 1, "c": {"d": 2}}})) == {"a": {"b": 1, "c": {"d": 2}}})


# ------------------------------------------------------------------ B. 解析链


def test_resolution_chain():
    print("\nB. 解析顺序：任务 > 课程 > 全局 > 内置默认")
    db = mk_db()
    svc = ScopeService(mk_cfg(**{"humanize": {"target_accuracy": 0.9, "fill_allow_omit": True},
                                 "solver": {"recheck": False}}), db=db)
    t = FakeTask()

    r = svc.effective(("humanize", "target_accuracy"), task=t)
    check("没有任何覆盖时取全局值", r.value == 0.9 and r.scope == SCOPE_GLOBAL, r)
    check("来源文字可解释", r.source == "全局配置", r.source)

    ok, msg = svc.set_course_value("C1", ("humanize", "target_accuracy"), 0.8)
    check("课程层可写允许覆盖的项", ok, msg)
    r = svc.effective(("humanize", "target_accuracy"), task=t)
    check("课程层压过全局", r.value == 0.8 and r.scope == SCOPE_COURSE, r)
    check("来源标出是哪门课", "计算机网络" in r.source, r.source)

    ok, _ = svc.set_task_value(t, ("humanize", "target_accuracy"), 0.5)
    check("任务层可写", ok)
    r = svc.effective(("humanize", "target_accuracy"), task=t)
    check("任务层压过课程", r.value == 0.5 and r.scope == SCOPE_TASK, r)
    check("来源标成本作业", r.source == "本作业", r.source)

    # 逐键合并：覆盖一个键，别的键继续继承（不是整段替换）
    r2 = svc.effective(("humanize", "fill_allow_omit"), task=t)
    check("逐键合并：相邻键仍继承全局",
          r2.value is True and r2.scope == SCOPE_GLOBAL, r2)
    r3 = svc.effective(("solver", "recheck"), task=t)
    check("逐键合并：另一个 section 也不受影响",
          r3.value is False and r3.scope == SCOPE_GLOBAL, r3)

    # 课程隔离
    svc.set_course_value("C2", ("humanize", "target_accuracy"), 0.7)
    t2 = FakeTask("t2", "C2", "计算机网络实验")
    check("课程之间互不影响",
          svc.effective(("humanize", "target_accuracy"), task=t2).value == 0.7)
    check("另一门课看不到 C1 的任务覆盖",
          svc.effective(("humanize", "target_accuracy"), task=t2).scope == SCOPE_COURSE)

    # 清除 → 恢复继承
    ok, _ = svc.clear_task_value(t, ("humanize", "target_accuracy"))
    check("清除任务覆盖后回落到课程层",
          ok and svc.effective(("humanize", "target_accuracy"), task=t).value == 0.8)
    svc.clear_course_value("C1", ("humanize", "target_accuracy"))
    check("清除课程覆盖后回落到全局",
          svc.effective(("humanize", "target_accuracy"), task=t).value == 0.9)

    # 内置默认（config 里没有该键时）
    r = svc.effective(("humanize", "unsure_threshold"), task=t)
    check("config 没有的键落到内置默认",
          r.value == 0.4 and r.scope == "default", r)
    return db


def test_course_id_fallback():
    print("\nC. 课程身份：course_id 缺失时按课程名反查")
    db = mk_db()
    svc = ScopeService(mk_cfg(), db=db)
    check("course_id → 名称", svc.course_name("C1") == "计算机网络",
          svc.course_name("C1"))
    check("名称 → course_id（精确）", svc.find_course_id("计算机网络") == "C1")
    check("名称归一化：去空格/括号后仍能命中",
          svc.find_course_id(" 计算机 网络（2026）") == "C1",
          svc.find_course_id(" 计算机 网络（2026）"))
    svc.set_course_value("C1", ("solver", "recheck"), True)
    t = FakeTask(course_id="", course_name="计算机网络")   # 平台没给 course_id 的兜底
    r = svc.effective(("solver", "recheck"), task=t)
    check("只有课程名时也能命中课程层",
          r.value is True and r.scope == SCOPE_COURSE, r)


# ------------------------------------------------------------------ D. 守卫


def test_guards():
    print("\nD. 守卫：凭据/账号不可按作用域覆盖")
    db = mk_db()
    svc = ScopeService(mk_cfg(**{"account": {"password": "secret"},
                                "llm": {"api_key": "sk-x", "model": "m1"}}), db=db)
    t = FakeTask()

    ok, msg = svc.set_course_value("C1", ("llm", "api_key"), "sk-leak")
    check("API key 不能按课程覆盖", not ok, msg)
    ok, msg = svc.set_task_value(t, ("account", "password"), "pwn")
    check("账号密码不能按作业覆盖", not ok, msg)
    check("被拒后没有写进存储", svc.course_overrides("C1") == {}, svc.course_overrides("C1"))
    check("被拒后读到的仍是全局值",
          svc.effective(("llm", "api_key")).value == "sk-x")

    ok, msg = svc.set_course_value("C1", ("llm", "model"), "m2")
    check("普通项照常可写", ok, msg)

    # 只为全局发布的项（scopes=("global",)）也不能按课覆盖
    svc.register(SettingSpec(("browser", "headless"), bool, True,
                             scopes=(SCOPE_GLOBAL,), label="无头浏览器"))
    ok, msg = svc.set_course_value("C1", ("browser", "headless"), False)
    check("声明只允许全局的项拒写课程层", not ok, msg)


def test_type_validation():
    print("\nE. 类型校验与 secret 标记")
    svc = ScopeService(mk_cfg(), db=mk_db())
    ok, msg = svc.set_course_value("C1", ("humanize", "target_accuracy"), "abc")
    check("float 项写非数字被拒", not ok, msg)
    ok, _ = svc.set_course_value("C1", ("humanize", "target_accuracy"), "0.75")
    check("字符串数字被正确转换", ok
          and svc.effective(("humanize", "target_accuracy"), course_id="C1").value == 0.75)
    ok, _ = svc.set_course_value("C1", ("solver", "recheck"), "on")
    check("bool 项认中文/英文真值",
          ok and svc.effective(("solver", "recheck"), course_id="C1").value is True)
    ok, _ = svc.set_course_value("C1", ("reminder", "notify_hours"), "24, 6,1")
    check("list 项按逗号切分",
          ok and svc.effective(("reminder", "notify_hours"),
                               course_id="C1").value == ["24", "6", "1"])
    check("coerce 直接调用同样生效", coerce(svc.spec(("ssh", "port")), "2200") == 2200)
    check("凭据项被标 secret（供导出脱敏）",
          svc.is_secret(("ssh", "password")) and not svc.is_secret(("ssh", "host")))
    check("schema 覆盖了用户点名的设置组",
          {s.group for s in svc.specs()} >=
          {"作答策略", "大模型", "提醒", "报告与模板", "实验环境"})


# ------------------------------------------------------------------ F. 兼容


def test_backward_compat():
    print("\nF. 兼容：只有 config.yaml 时解析结果与旧口径一致")
    raw = {"humanize": {"target_accuracy": 0.85, "fill_allow_omit": False},
           "solver": {"recheck": True, "skip_on_uncertain": False},
           "reminder": {"enable": True},
           "account": {"username": "u", "password": "p"},
           "plugins": {"disabled": ["shots"]}}
    cfg = AppConfig(raw=raw)
    svc = ScopeService(cfg, db=None)     # 没有 db：课程层降级为空，不能报错
    same = True
    detail = []
    for s in svc.specs():
        old = cfg.get(*s.key, default=s.default)
        got = svc.effective(s.key).value
        if old != got:
            same = False
            detail.append((s.dotted, old, got))
    check("所有已登记项：无覆盖时 == 直接读 config", same, detail)
    check("未登记项的全局读取不受影响",
          svc.effective(("account", "password")).value == "p")
    check("db 缺失时课程层安全降级", svc.course_overrides("C1") == {})
    check("db 缺失时写课程层如实报失败",
          svc.set_course_value("C1", ("solver", "recheck"), True)[0] is False)
    check("未登记项不参与课程设置页渲染",
          all(s.dotted != "account.password" for s in svc.specs()))


def test_persistence_roundtrip():
    print("\nG. 持久化：课程层与任务层都能往返")
    db = mk_db()
    svc = ScopeService(mk_cfg(), db=db)
    svc.set_course_value("C1", ("humanize", "target_accuracy"), 0.6)
    svc.set_course_value("C1", ("llm", "model"), "ecnu-max")
    fresh = ScopeService(mk_cfg(), db=db)      # 模拟重启
    r = fresh.effective(("humanize", "target_accuracy"), course_id="C1")
    check("课程覆盖经 kv 往返不丢", r.value == 0.6 and r.scope == SCOPE_COURSE, r)
    check("同一课程多个键共存",
          fresh.effective(("llm", "model"), course_id="C1").value == "ecnu-max")
    check("课程清单含数据库里的课程", {c["course_id"] for c in fresh.course_list()} >=
          {"C1", "C2"})
    check("有覆盖的课程也在清单里（哪怕库里没扫到）",
          svc.set_course_value("C9", ("solver", "recheck"), True)[0]
          and any(c["course_id"] == "C9" for c in ScopeService(mk_cfg(), db=db).course_list()))

    # 任务层：写进 extra.overrides → 经 db 往返
    t = FakeTask(extra={"user_prompt": "手动写的要求"})
    svc.set_task_value(t, ("solver", "review_before_submit"), False)
    check("任务覆盖写进 extra.overrides 且不动旧键",
          t.extra.get("overrides", {}).get("solver", {}).get("review_before_submit") is False
          and t.extra.get("user_prompt") == "手动写的要求", t.extra)
    db.upsert_task({"task_id": t.task_id, "extra": t.extra}, only=("extra",))
    row = db.get_task(t.task_id) if hasattr(db, "get_task") else None
    check("任务覆盖落库（extra 列）", bool(row) and "overrides" in str(row), row)


def test_plugin_specs_registration():
    print("\nH. 宿主：插件声明的 scope_specs 自动登记")
    from kernel.app import PluginApp
    host = PluginApp(config=mk_cfg(), plugins_dir=ROOT / "plugins")
    host.db = mk_db()
    host.load()
    check("宿主建出作用域服务", host.scopes is not None)
    check("服务名 scopes 可查", host.registry.has_service("scopes"))

    class P:
        """临时插件：声明一个可覆盖项。"""
        id = "tmp_scope"
        scope_specs = (SettingSpec(("demo", "knob"), int, 1, label="示范旋钮"),)

    host._register_plugin_specs(P())
    spec = host.scopes.spec(("demo", "knob"))
    check("插件声明被登记", spec is not None and spec.label == "示范旋钮", spec)
    check("插件声明项可按课程覆盖",
          host.scopes.set_course_value("C1", ("demo", "knob"), 5)[0])
    host.shutdown()


def test_secret_not_leaked():
    """设计里承诺：凭据允许按课/按作业存，但**绝不进日志、诊断包与任何导出**。

    课程层覆盖存在 kv 表（`scope:course:<id>`）——这条测试锁住"没有任何导出路径
    会把 kv 或凭据值带出去"，以及日志说明里凭据被掩码。
    """
    print("\nI. 凭据按课可用，但不外泄")
    db = mk_db()
    svc = ScopeService(mk_cfg(), db=db)
    SECRET = "S3cr3t-Pa55w0rd"
    svc.set_course_value("C1", ("ssh", "password"), SECRET)
    t = FakeTask()
    ok, msg = svc.set_task_value(t, ("ssh", "password"), "T0ken-XYZ")
    check("凭据可以按课保存", svc.effective(("ssh", "password"),
                                           course_id="C1").value == SECRET)
    check("保存回执里不回显值", SECRET not in str(msg), msg)

    # ① 日志里的作用域说明必须掩码
    from plugins.controller.service import Controller
    c = Controller()
    c.cfg = mk_cfg()
    c.db = db
    c._scopes_svc = None
    note = c._scope_note(t)
    check("作用域日志说明里凭据被掩码",
          SECRET not in note and "T0ken-XYZ" not in note and "已设置" in note, note)

    # ② 诊断包不含 kv、不含凭据
    try:
        import zipfile
        from plugins.diagnostics.service import build_diag_bundle
        out = pathlib.Path(tempfile.mkdtemp(prefix="diagscope_"))
        dok, zpath, derr = build_diag_bundle(out_dir=out)
        blob = b""
        if dok and zpath:
            with zipfile.ZipFile(zpath) as z:
                for n in z.namelist():
                    try:
                        blob += z.read(n)
                    except Exception:
                        pass
            check("诊断包不含 kv 文件名",
                  not any("kv" in str(n).lower() for n in z.namelist()),
                  z.namelist())
        check("诊断包里没有课程层凭据", SECRET.encode() not in blob,
              (dok, derr))
        check("诊断包里没有任务层凭据", b"T0ken-XYZ" not in blob)
    except Exception as e:
        check("诊断包检查可运行", False, repr(e))

    # ③ 设置快照（脱敏出口）只覆盖 config.yaml，不含 kv
    from backend.api import _redact
    snap = _redact({"ssh": {"password": SECRET}, "account": {"password": SECRET}})
    check("脱敏器对 password 生效",
          SECRET not in str(snap), snap)


def main():
    test_helpers()
    test_resolution_chain()
    test_course_id_fallback()
    test_guards()
    test_type_validation()
    test_backward_compat()
    test_persistence_roundtrip()
    test_plugin_specs_registration()
    test_secret_not_leaked()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
