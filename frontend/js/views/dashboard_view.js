import { api } from "../api.js";
const { ref, computed, onMounted } = Vue;
export const DashboardView = {
  setup() {
    const data = ref(null);
    const expo = ref(null);
    const health = ref(null);
    const err = ref("");
    const msg = ref("");
    const busy = ref(false);

    const review = computed(() => (data.value && data.value.audit_export) || null);
    const matched = computed(() => !!(review.value && review.value.reconciled));
    const skeleton = computed(() => (health.value ? health.value.skeleton : ""));
    const marks = computed(() => (expo.value && expo.value.contention_marks) || []);
    const officialExports = computed(() => (expo.value && expo.value.official) || []);
    const shadowExports = computed(() => (expo.value && expo.value.shadows) || []);

    async function reload() {
      err.value = "";
      try {
        health.value = await api("/api/health");
        data.value = await api("/api/dashboard");
        try { expo.value = await api("/api/audit/export"); } catch (_) { expo.value = null; }
      } catch (e) { err.value = e.message || String(e); }
    }

    async function createExport(useShadow) {
      err.value = ""; msg.value = ""; busy.value = true;
      try {
        const res = await api("/api/audit/export", {
          method: "POST",
          body: JSON.stringify({
            use_shadow: useShadow,
            summary: useShadow ? "总览乙路径：影子审计导出草案" : "总览甲路径：正式审计导出",
          }),
        });
        msg.value = useShadow
          ? `影子草案 #${res.id} 已落，正式列表零改，待升正`
          : `正式导出 #${res.id} 完成，含争用败方 ${res.loser_count} 行`;
        await reload();
      } catch (e) {
        err.value = (e && e.message) || String(e);
        await reload();
      } finally { busy.value = false; }
    }

    onMounted(reload);
    return { data, expo, health, skeleton, err, msg, busy, review, matched, marks, officialExports, shadowExports, reload, createExport };
  },
  template: `
  <div class="grid">
    <div class="panel span-12">
      <h2>发布控制台</h2>
      <p class="muted">{{ skeleton }}</p>
      <div class="err" v-if="err">{{ err }}</div>
    </div>
    <div class="panel span-4" v-if="data"><div class="muted">开关数</div><p class="stat">{{ data.flags }}</p></div>
    <div class="panel span-4" v-if="data"><div class="muted">已生效</div><p class="stat">{{ data.active }}</p></div>
    <div class="panel span-4" v-if="data"><div class="muted">开放影子发布</div><p class="stat">{{ data.open_shadows }}</p></div>

    <div class="panel span-4" v-if="data">
      <div class="muted">总览争用计数</div>
      <p class="stat" :class="{'danger': data.contention_count > 0}">{{ data.contention_count }}</p>
    </div>
    <div class="panel span-4" v-if="review">
      <div class="muted">导出败方行数（最近正式导出）</div>
      <p class="stat" :class="{'danger': !matched}">{{ review.loser_count }}</p>
    </div>
    <div class="panel span-4" v-if="review">
      <div class="muted">已复核导出 / 未升正草案</div>
      <p class="stat" :class="{'warn': review.open_drafts > 0}">
        {{ review.reviewed_count }}<span class="muted" style="font-size:1rem"> / {{ review.open_drafts }}</span>
      </p>
    </div>

    <div class="panel span-12" v-if="review">
      <h2>审计导出 · 争用败方联查（grayroll-15）</h2>
      <p class="hint">
        审计导出必须带上争用败方痕；导出败方行数与总览争用计数一致，汇总才允许标完成。
        甲路径直接写正式完成态；乙路径先落影子草案，未升正不计复核。双会话抢「审计导出互斥」时败方只记争用痕。
      </p>
      <p>
        <span class="pill" :class="matched ? '' : 'warn'">
          {{ matched ? '败方一致 · 汇总已标完成' : '汇总未标完成：导出败方行与争用计数对不上或缺导出' }}
        </span>
        &nbsp; 导出败方行数 <b>{{ review.loser_count }}</b>
        ｜总览争用计数 <b>{{ data.contention_count }}</b>
        ｜已复核 <b>{{ review.reviewed_count }}</b>
        ｜未升正草案 <b>{{ review.open_drafts }}</b>
      </p>
      <button class="btn" :disabled="busy" @click="createExport(false)">甲路径：正式导出（带败方痕）</button>
      &nbsp;
      <button class="btn secondary" :disabled="busy" @click="createExport(true)">乙路径：影子导出草案</button>
      &nbsp;
      <button class="btn secondary" @click="reload">刷新联查</button>
      <p class="muted" v-if="msg" style="color:var(--ok)">{{ msg }}</p>
      <div class="err" v-if="err">{{ err }}</div>

      <div class="grid" style="margin-top:0.8rem">
        <div class="span-6">
          <h2>争用段（败方痕）</h2>
          <table>
            <thead><tr><th>ID</th><th>互斥键</th><th>败方</th><th>胜方</th></tr></thead>
            <tbody>
              <tr v-for="m in marks" :key="'c'+m.id">
                <td>{{ m.id }}</td><td><code>{{ m.lock_key }}</code></td>
                <td class="pill danger">{{ m.loser }}</td><td>{{ m.winner }}</td>
              </tr>
              <tr v-if="!marks.length">
                <td colspan="4" class="matrix-empty">暂无争用痕</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="span-6">
          <h2>正式导出列表（败方行）</h2>
          <table>
            <thead><tr><th>ID</th><th>状态</th><th>败方行</th><th>复核</th></tr></thead>
            <tbody>
              <tr v-for="e in officialExports" :key="'e'+e.id">
                <td>{{ e.id }}</td>
                <td><span class="pill" :class="e.reconciled ? '' : 'danger'">{{ e.status }}</span></td>
                <td>{{ e.actual_loser_rows }}/{{ e.contention_count }}</td>
                <td><span class="pill" :class="e.reviewed ? '' : 'warn'">{{ e.reviewed ? '已复核' : '未复核' }}</span></td>
              </tr>
              <tr v-if="!officialExports.length">
                <td colspan="4" class="matrix-empty">正式导出列表为空（甲路径写入或草案升正后出现）</td>
              </tr>
            </tbody>
          </table>
          <h2 style="margin-top:1rem">影子导出草案（未升正不算复核）</h2>
          <table>
            <thead><tr><th>ID</th><th>状态</th><th>败方可见行</th></tr></thead>
            <tbody>
              <tr v-for="s in shadowExports" :key="'s'+s.id">
                <td>{{ s.id }}</td>
                <td><span class="pill warn">{{ s.status }} · 未复核</span></td>
                <td>{{ s.actual_loser_rows }}</td>
              </tr>
              <tr v-if="!shadowExports.length">
                <td colspan="3" class="matrix-empty">暂无影子导出草案</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="panel span-6" v-if="data">
      <h2>状态分布</h2>
      <table><thead><tr><th>状态</th><th>数量</th></tr></thead>
      <tbody><tr v-for="s in data.by_status" :key="s.status"><td>{{ s.label }}</td><td>{{ s.c }}</td></tr></tbody></table>
    </div>
    <div class="panel span-6" v-if="data">
      <h2>最近变更</h2>
      <table><thead><tr><th>动作</th><th>详情</th><th>操作者</th></tr></thead>
      <tbody><tr v-for="h in data.recent" :key="h.id"><td>{{ h.action }}</td><td>{{ h.detail }}</td><td>{{ h.actor }}</td></tr></tbody></table>
      <button class="btn secondary" style="margin-top:0.7rem" @click="reload">刷新</button>
    </div>
  </div>`
};
