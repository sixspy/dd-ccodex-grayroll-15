import { api } from "../api.js";
const { ref, onMounted } = Vue;

const ACTION_LABELS = {
  audit_export: "审计导出完成",
  audit_export_shadow: "审计导出草案",
  audit_export_promote: "审计导出升正",
  audit_export_complete: "审计导出复核完成",
  audit_export_complete_rejected: "完成态被拒（败方缺失）",
  publish: "正式发布",
  release_shadow: "发布影子草案",
  release_promote: "发布草案升正",
  restore: "熔断恢复",
};

export const HistoryView = {
  setup() {
    const items = ref([]); const err = ref("");
    const actionFilter = ref("");
    async function reload() {
      try {
        const q = actionFilter.value ? `?action=${encodeURIComponent(actionFilter.value)}` : "";
        items.value = (await api("/api/history" + q)).items || [];
      }
      catch (e) { err.value = e.message || String(e); }
    }
    function label(a) { return ACTION_LABELS[a] || a; }
    onMounted(reload);
    return { items, err, actionFilter, reload, label };
  },
  template: `
  <div class="panel">
    <h2>变更历史</h2>
    <p class="muted">审计导出的甲路径完成、乙路径草案/升正与“完成态被拒”都会在此留痕，与争用段分开可查。</p>
    <div class="field" style="max-width:320px">
      <label>按动作过滤（如 audit_export）</label>
      <input v-model="actionFilter" placeholder="audit_export" @keyup.enter="reload" />
    </div>
    <button class="btn secondary" style="margin-bottom:0.6rem" @click="reload">应用过滤</button>
    <div class="err" v-if="err">{{ err }}</div>
    <table>
      <thead><tr><th>时间动作</th><th>开关</th><th>环境</th><th>详情</th><th>操作者</th></tr></thead>
      <tbody>
        <tr v-for="it in items" :key="it.id">
          <td><span class="pill" :class="String(it.action).includes('rejected') ? 'danger' : ''">{{ label(it.action) }}</span> <span class="muted">{{ it.action }}</span></td>
          <td>{{ it.flag_key || '-' }}</td><td>{{ it.env_code || '-' }}</td>
          <td>{{ it.detail }}</td><td>{{ it.actor }}</td>
        </tr>
      </tbody>
    </table>
    <button class="btn secondary" style="margin-top:0.7rem" @click="reload">刷新</button>
  </div>`
};
