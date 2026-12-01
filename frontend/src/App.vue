<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">施工作业日志台</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">施工员、监理和项目经理协同填报每日作业日志、核对工序验收、追踪材料进场与设备调度。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "作业日志", path: "/daily_log" }, { label: "材料进场", path: "/material_in" }, { label: "设备调度", path: "/equipment" }, { label: "工序验收", path: "/inspection" }, { label: "安全检查", path: "/safety" }, { label: "班组登记", path: "/worker" }, { label: "砼浇筑记录", path: "/concrete" }, { label: "钢筋验收", path: "/rebar" }, { label: "钢筋证书回执", path: "/rebar-certificates" }, { label: "模板拆除", path: "/formwork" }, { label: "检测报告", path: "/test_report" }, { label: "变更签证", path: "/change_order" }, { label: "气象观测", path: "/weather_log" }, { label: "余料退场", path: "/material_out" }, { label: "节点计划", path: "/milestone" }, { label: "现场影像", path: "/photo_log" }, { label: "分包管理", path: "/subcontractor" }, { label: "工器具领用", path: "/tooling" }, { label: "止水节点", path: "/water_stop" }, { label: "整改记录", path: "/rectify" }, { label: "竣工移交", path: "/completion" }]
</script>
