"""业务路由汇总：专项接口先注册，通用模块资源路由兜底。"""
from __future__ import annotations

from app.routers import port_call, resource

ROUTERS = [port_call, resource]
