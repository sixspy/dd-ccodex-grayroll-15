import { api } from "../api.js";
const { ref, computed, onMounted } = Vue;
export const ReleasesView = {
  setup() {
    const official = ref([]); const shadows = ref([]);
    const review = ref(null);
    const auditExpo = ref(null);
    const form = ref({
      flag_id: 3, env_id: 1, kind: "percent", percent: 30, cohort_id: null,
      summary: "开发环境三成灰度试跑", use_shadow: false,
    });
    const err = ref(""); const msg = ref(""); const busy = ref(false);

    const reconciled = computed(() => !!(review.value && review.value.reconciled));
    const auditDrafts = computed(() => (auditExpo.value && auditExpo.value.shadows) || []);

    async function reload() {
      const res = await api("/api/releases");
      official.value = res.official || []; shadows.value = res.shadows || [];
      review.value = res.audit_review || null;
      try { auditExpo.value = await api("/api/audit/export"); } catch (_) { auditExpo.value = null; }
    }
    async function publish() {
      err.value = ""; msg.value = "";
      try {
        const body = { ...form.value, cohort_id: form.value.cohort_id || null };
        const res = await api("/api/releases/publish", { method: "POST", body: JSON.stringify(body) });
        msg.value = `已提交：${res.mode}`; await reload();
      } catch (e) { err.value = e.message || String(e); }
    }
    async function promote(id) {
      err.value = "";
      try { await api(`/api/releases/shadow/${id}/promote`, { method: "POST", body: "{}" }); await reload(); }
      catch (e) { err.value = e.message || String(e); }
    }
    async function createAuditExport(useShadow) {
      err.value = ""; msg.value = ""; busy.value = true;
      try {
        const res = await api("/api/audit/export", {
          method: "POST",
          body: JSON.stringify({ use_shadow: useShadow, summary: useShadow ? "发布复核乙路径影子导出" : "发布复核甲路径正式导出" }),
        });
        msg.value = useShadow ? `审计导出草案 #${res.id} 已落，待升正` : `审计导出 #${res.id} 完成`;
        await reload();
      } catch (e) { err.value = e.message || String(e); await reload(); }
      finally { busy.value = false; }
    }
    async function promoteAuditDraft(id) {
      err.value = ""; msg.value = "";
      try {
        await api(`/api/audit/export/shadow/${id}/promote`, { method: "POST", body: "{}" });
        msg.value = `审计导出草案 #${id} 已升正并计复核`;
        await reload();
      } catch (e) { err.value = e.message || String(e); }
    }
    onMounted(reload);
    return {
      official, shadows, review, auditExpo, auditDrafts, reconciled, form, err, msg, busy,
      publish, promote, reload, createAuditExport, promoteAuditDraft,
    };
  },
  template: `
  <div class="grid">
    <div class="panel span-12" v-if="review">
      <h2>发布复核 · 审计导出争用联查</h2>
      <p class="hint">
        总览争用计数 {{ review.contention_count }} 起；最近导出败方行 {{ review.loser_count }} 行。
        两者一致才允许汇总标完成；未升正的影子导出草案（{{ review.open_drafts }}）一律不算已复核。
      </p>
      <p>
        <span class="pill" :class="reconciled ? '' : 'danger'">
          {{ reconciled ? '复核一致：导出败方行 = 争用计数' : '复核对不上：汇总不得标完成' }}
        </span>
        &nbsp;已复核导出 {{ review.reviewed_count }} ｜ 未升正草案 {{ review.open_drafts }}
      </p>
      <button class="btn" :disabled="busy" @click="createAuditExport(false)">甲：正式审计导出</button>
      &nbsp;
      <button class="btn secondary" :disabled="busy" @click="createAuditExport(true)">乙：影子导出草案</button>
      &nbsp;
      <button class="btn secondary" @click="reload">刷新复核</button>
      <p class="muted" v-if="msg" style="color:var(--ok)">{{ msg }}</p>
      <div class="err" v-if="err">{{ err }}</div>

      <table v-if="auditDrafts.length" style="margin-top:0.7rem">
        <thead><tr><th>审计草案ID</th><th>状态</th><th>败方可见行</th><th></th></tr></thead>
        <tbody>
          <tr v-for="s in auditDrafts" :key="'ae'+s.id">
            <td>{{ s.id }}</td>
            <td><span class="pill warn">{{ s.status }} · 未升正不复核</span></td>
            <td>{{ s.actual_loser_rows }}/{{ s.contention_count }}</td>
            <td>
              <button class="btn secondary" v-if="s.status==='open'" @click="promoteAuditDraft(s.id)">升正并复核</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel span-5">
      <h2>发布生效</h2>
      <p class="hint">默认甲路径：同事务写正式配置并升版本。勾选影子则走乙路径。</p>
      <div class="field"><label>开关ID</label><input type="number" v-model.number="form.flag_id" /></div>
      <div class="field"><label>环境ID</label><input type="number" v-model.number="form.env_id" /></div>
      <div class="field"><label>类型</label>
        <select v-model="form.kind"><option>percent</option><option>cohort</option><option>percent_and_cohort</option></select>
      </div>
      <div class="field"><label>比例</label><input type="number" v-model.number="form.percent" /></div>
      <div class="field"><label>说明</label><textarea v-model="form.summary" rows="2"></textarea></div>
      <div class="field"><label><input type="checkbox" v-model="form.use_shadow" /> 使用影子草案</label></div>
      <button class="btn" @click="publish">提交发布</button>
      <p class="muted" v-if="msg">{{ msg }}</p>
      <div class="err" v-if="err">{{ err }}</div>
    </div>
    <div class="panel span-7">
      <h2>正式发布</h2>
      <table><thead><tr><th>开关</th><th>环境</th><th>版本</th><th>说明</th></tr></thead>
      <tbody>
        <tr v-for="r in official" :key="r.id">
          <td>{{ r.flag_key }}</td><td>{{ r.env_code }}</td><td>v{{ r.version }}</td><td>{{ r.summary }}</td>
        </tr>
      </tbody></table>
      <h2 style="margin-top:1rem">影子发布</h2>
      <table><thead><tr><th>ID</th><th>开关</th><th>状态</th><th></th></tr></thead>
      <tbody>
        <tr v-for="s in shadows" :key="'s'+s.id">
          <td>{{ s.id }}</td><td>{{ s.flag_id }}</td><td>{{ s.status }}</td>
          <td><button class="btn secondary" v-if="s.status==='open'" @click="promote(s.id)">升正</button></td>
        </tr>
      </tbody></table>
    </div>
  </div>`
};
