# 施工作业日志台

施工员、监理和项目经理协同填报每日作业日志、核对工序验收、追踪材料进场与设备调度。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 作业日志 | `daily_log` | 日志 | 施工日期、施工部位、作业内容 |
| 材料进场 | `material_in` | 材料进场 | 材料名称、规格型号、进场数量 |
| 设备调度 | `equipment` | 设备 | 设备名称、设备型号、调度时间 |
| 工序验收 | `inspection` | 工序验收 | 工序名称、验收日期、验收结果 |
| 安全检查 | `safety` | 安全检查 | 检查日期、检查部位、隐患描述 |
| 班组登记 | `worker` | 班组 | 班组名称、值班日期、出勤人数 |
| 砼浇筑记录 | `concrete` | 砼浇筑 | 浇筑部位、浇筑方量、配合比编号 |
| 钢筋验收 | `rebar` | 钢筋验收 | 验收部位、规格等级、绑扎间距 |
| 模板拆除 | `formwork` | 模板拆除 | 拆除部位、浇筑日期、养护天数 |
| 检测报告 | `test_report` | 检测报告 | 报告编号、检测项目、检测结果 |
| 变更签证 | `change_order` | 变更签证 | 变更内容、变更原因、工程量增减 |
| 气象观测 | `weather_log` | 气象观测 | 观测时间、温度读数、风速等级 |
| 余料退场 | `material_out` | 余料退场 | 材料名称、退场数量、退场原因 |
| 节点计划 | `milestone` | 节点计划 | 节点名称、计划日期、实际日期 |
| 现场影像 | `photo_log` | 现场影像 | 拍摄日期、拍摄部位、影像描述 |
| 分包管理 | `subcontractor` | 分包管理 | 分包单位、承包范围、进场日期 |
| 工器具领用 | `tooling` | 工器具 | 工具名称、规格型号、领用数量 |
| 止水节点 | `water_stop` | 止水节点 | 节点部位、止水材料、施工日期 |
| 整改记录 | `rectify` | 整改记录 | 整改事项、责任班组、整改期限 |
| 竣工移交 | `completion` | 竣工移交 | 移交项目、移交日期、接收单位 |

## 钢筋证书 C19/G8 专项工作流

除 18 个通用模块外，工作台新增“钢筋证书回执”页面（前端路由 `/rebar-certificates`，导航项位于“钢筋验收”之后）和 `/api/rebar-certificates` 专用接口，固化以下业务规则：

- 上传 C19 钢筋证书清单/炉批报告文件；原文件按 SHA-256 幂等，重复上传沿用原导入回执。
- 导入回执分列“已签发原件”和“仅有数量、编号的待补行”；报告身份按炉批、清单、项目、编号、版本共同确定，邻炉批同号报告独立。
- G8 按证书导入回执领用 R9/C19 报告并登记分项核证；G8 只接受 R9/C19 的有效原件。
- 弯曲 V1 作废后保留历史；弯曲 V2 签发联可由核证员当面验签并登记原件编号、炉批和验签时间。
- 副联未归档不阻止以当面验签签发联办理一次监理签验；签验回执保存当时两项证据快照。
- 副联迟到后按原签发编号归档，同步副联签发编号和实际收件时间；当前取证列表把 G8 原验签时间与副联实收情况分开显示，不回溯改写已完成的签验回执。
- G8 重复签验返回 409；缺少可用证据时可生成退回检测报告的复核任务。

可直接运行端到端场景（使用标准库，无需额外依赖）：

```bash
# 终端 1：启动后端
cd backend
REBAR_CERTIFICATE_STATE=runtime/rebar_certificate_c19.json \
WORKBENCH_DB=runtime/workbench_c19.sqlite3 \
./.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# 终端 2：执行 R9/C19 场景并生成 verification/c19/run-report.md
cd /workspace
python3 scripts/run_c19_scenario.py \
  --base-url http://127.0.0.1:8000 \
  --fixture-dir scenario/c19 \
  --output-dir verification/c19

# 回归测试
cd backend
PYTHONPATH=. ./.venv/bin/python -m unittest discover -s tests -v
```

前端开发服务器默认把 `/api` 代理到 `http://127.0.0.1:8000`；若后端使用其他端口，可用 `VITE_PROXY_TARGET=http://127.0.0.1:8011 npm run dev` 覆盖。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
