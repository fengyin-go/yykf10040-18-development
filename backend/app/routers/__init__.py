"""业务路由汇总：专用钢筋证书工作流先于通用资源路由注册。"""
from __future__ import annotations

from app.routers import rebar_certificate, resource

# 每个元素是路由模块；main.py 调用 module.router 注册。
# 专用路由包含 /api/rebar-certificates/... 多段路径，必须放在
# /api/{module}/{entry_id} 通用路由之前，避免被整数 ID 路由提前拦截。
ROUTERS = [rebar_certificate, resource]
