# -*- coding: utf-8 -*-
"""profile 插件：个人信息与课表。"""
from __future__ import annotations
from kernel.plugin import Plugin


class ProfilePlugin(Plugin):
    id = "profile"
    name = "个人信息与课表"
    version = "1.0.0"
    description = "姓名/学号/班级 + 课程→任课教师映射（data/profile.yaml）"
    requires = ("document",)
    provides = ("profile", "profile_factory")
    config_section = "profile"
    config_defaults = {}

    def setup(self, app) -> None:
        from plugins.profile.service import Profile, Course  # noqa: F401
        app.registry.register_service("profile_factory", lambda: Profile())