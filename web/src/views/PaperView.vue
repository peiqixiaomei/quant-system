<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '../api/client'
import type {
  PaperOrder,
  PaperOrdersResponse,
  PaperPnl,
  PaperPnlPosition,
} from '../api/types'
import { useAsync } from '../composables/useAsync'
import { fmtInt, fmtMoney, fmtPct, tone } from '../design/format'
import Panel from '../components/ui/Panel.vue'
import Stat from '../components/ui/Stat.vue'
import DataTable from '../components/ui/DataTable.vue'
import type { Column } from '../components/ui/types'
import LoadingState from '../components/ui/LoadingState.vue'
import ErrorState from '../components/ui/ErrorState.vue'
import EmptyState from '../components/ui/EmptyState.vue'
import Badge from '../components/ui/Badge.vue'

/**
 * 模拟盘：账本事实（/orders）与盈亏重算（/pnl）分两块展示。
 * 盈亏全部来自后端 /paper/accounts/{id}/pnl，前端只格式化，不估算。
 */
const accountId = ref('')
const submitted = ref('')
/** 估值日；空 = 不传，后端取行情库最新交易日。 */
const pnlDate = ref('')

const detail = useAsync<PaperOrdersResponse>(() => api.paperOrders(submitted.value))
const pnl = useAsync<PaperPnl>(() => api.paperPnl(submitted.value, pnlDate.value || undefined))

function load() {
  const id = accountId.value.trim()
  if (!id) return
  submitted.value = id
  detail.run()
  pnl.run()
}

/** 已查询过账户时，改估值日立即按新日期重算盈亏（无需再点查询）。 */
watch(pnlDate, () => {
  if (submitted.value) pnl.run()
})

const acc = computed(() => detail.data.value?.account ?? null)
const orders = computed<PaperOrder[]>(() => detail.data.value?.orders ?? [])
const trades = computed<PaperOrder[]>(() => detail.data.value?.trades ?? [])
const positions = computed(() => pnl.data.value?.positions ?? [])
const p = computed(() => pnl.data.value)
const missingCloses = computed(() => p.value?.missing_closes ?? [])

/**
 * 契约 v0.8：order_date 是决策日（永不改写），fill_date 是成交日
 * （pending/rejected 为 null）。两列分开显示，不合并成含糊的「日期」。
 */
const orderColumns: Column<PaperOrder>[] = [
  { key: 'order_date', label: '决策日', mono: true, width: '110px' },
  { key: 'fill_date', label: '成交日', mono: true, width: '110px' },
  { key: 'code', label: '代码', mono: true, width: '110px' },
  {
    key: 'side',
    label: '方向',
    width: '64px',
    format: (v) => (v === 'buy' ? '买入' : v === 'sell' ? '卖出' : String(v)),
  },
  { key: 'qty', label: '数量', align: 'right', format: (v) => fmtInt(v as number) },
  { key: 'price', label: '价格', align: 'right', format: (v) => fmtMoney(v as number) },
  { key: 'status', label: '状态', width: '90px' },
]

/** 成交表全是 filled 行，成交日即 fill_date；决策日仍保留，便于对照。 */
const tradeColumns: Column<PaperOrder>[] = orderColumns

const pnlPositionColumns: Column<PaperPnlPosition>[] = [
  { key: 'code', label: '代码', mono: true },
  { key: 'qty', label: '数量', align: 'right', format: (v) => fmtInt(v as number) },
  { key: 'avg_cost', label: '成本价', align: 'right', format: (v) => fmtMoney(v as number) },
  { key: 'cost_basis', label: '成本额', align: 'right', format: (v) => fmtMoney(v as number) },
  { key: 'close', label: '收盘价', align: 'right', format: (v) => fmtMoney(v as number) },
  { key: 'market_value', label: '市值', align: 'right', format: (v) => fmtMoney(v as number) },
  {
    key: 'unrealized_pnl',
    label: '浮动盈亏',
    align: 'right',
    tone: 'up-down',
    format: (v) => fmtMoney(v as number),
  },
]

const notFound = computed(() => detail.notFound.value || pnl.notFound.value)
const showEmptyPrompt = computed(() => !submitted.value)
/** 503：行情库无可用数据，无法估值。 */
const pnlUnavailable = computed(() => pnl.statusCode.value === 503)
</script>

<template>
  <div>
    <div class="page-head">
      <h1>模拟盘</h1>
      <form class="toolbar" @submit.prevent="load">
        <input v-model="accountId" type="text" placeholder="账户 id" class="acc-input" />
        <label class="date-label">估值日</label>
        <input v-model="pnlDate" type="date" class="date-input" />
        <button type="submit" :disabled="!accountId.trim() || detail.status.value === 'loading'">
          查询账户
        </button>
      </form>
    </div>

    <div class="disclaimer mb">
      模拟盘账本为研究用途，非实盘交易；盈亏由后端按 FIFO 口径重算，前端不做估算。估值日留空取最新交易日。
    </div>

    <EmptyState
      v-if="showEmptyPrompt"
      text="需要账户 id"
      hint="输入账户 id 后查询。业务库为空或账户不存在时后端返回 404。"
    />

    <LoadingState v-else-if="detail.status.value === 'loading' || pnl.status.value === 'loading'" />

    <EmptyState
      v-else-if="notFound"
      text="业务库暂无该账户"
      hint="后端 /paper/accounts/{id}/orders 或 /pnl 返回 404：账户不存在或业务库为空。可用 paper.demo 写入演示账户。"
    />

    <ErrorState
      v-else-if="detail.status.value === 'error' && pnl.status.value === 'error'"
      title="账户查询失败"
      :message="detail.error.value"
      retryable
      @retry="load()"
    />

    <template v-else>
      <ErrorState
        v-if="detail.status.value === 'error'"
        title="账户明细加载失败"
        :message="detail.error.value"
        retryable
        class="mb"
        @retry="detail.run()"
      />

      <!-- 盈亏面板 -->
      <Panel v-if="pnl.status.value === 'error'" title="盈亏 P·L" subtitle="/paper/accounts/{id}/pnl" class="mb">
        <EmptyState
          v-if="pnlUnavailable"
          compact
          text="行情库无可用数据，无法估值"
          hint="后端返回 503：stock_daily 中无可用收盘价，盈亏暂不可计算。"
        />
        <ErrorState
          v-else
          compact
          title="盈亏加载失败"
          :message="pnl.error.value"
          retryable
          @retry="pnl.run()"
        />
      </Panel>

      <Panel v-else-if="p" dense class="mb">
        <div class="acc-head">
          <div class="acc-name">
            <span class="acc-name-text">{{ acc?.name ?? p.account_id }}</span>
            <span class="acc-id mono muted">{{ p.account_id }}</span>
          </div>
          <span class="muted acc-created mono">估值日 {{ p.as_of }}</span>
        </div>

        <div class="pnl-row">
          <Stat label="总资产" :value="fmtMoney(p.total_assets)" unit="元" />
          <Stat label="现金" :value="fmtMoney(p.cash)" unit="元" />
          <Stat label="持仓市值" :value="fmtMoney(p.market_value)" unit="元" />
          <Stat label="已实现盈亏" :value="fmtMoney(p.realized_pnl)" :color="tone(p.realized_pnl)" />
          <Stat label="浮动盈亏" :value="fmtMoney(p.unrealized_pnl)" :color="tone(p.unrealized_pnl)" />
          <Stat label="总盈亏" :value="fmtMoney(p.total_pnl)" :color="tone(p.total_pnl)" />
          <Stat label="总收益率" :value="fmtPct(p.total_return * 100)" :color="tone(p.total_return)" hint="含费用" />
          <Stat label="本金" :value="fmtMoney(p.initial_cash)" unit="元" hint="成交现金流反推" />
        </div>

        <div v-if="missingCloses.length" class="missing-warn">
          <Badge variant="warn" label="缺收盘价" />
          <span>
            以下持仓缺收盘价，按成本估值：
            <b class="mono">{{ missingCloses.join('、') }}</b>
          </span>
        </div>
      </Panel>

      <div class="grid cols-2 mb">
        <Panel title="持仓 · 盈亏" :subtitle="`${positions.length} 只`">
          <DataTable
            :columns="pnlPositionColumns"
            :rows="positions"
            row-key="code"
            :max-height="360"
            dense
            empty-text="当前无持仓"
          />
        </Panel>

        <Panel title="成交" :subtitle="`${trades.length} 笔（status=filled）`">
          <DataTable
            :columns="tradeColumns"
            :rows="trades"
            row-key="order_id"
            :max-height="360"
            dense
            empty-text="暂无成交"
          />
        </Panel>
      </div>

      <Panel title="委托流水" :subtitle="`${orders.length} 笔`">
        <template #actions>
          <Badge variant="neutral" label="账本事实字段" />
        </template>
        <p class="col-note muted">
          <b>决策日</b>（order_date，永不改写）与 <b>成交日</b>（fill_date）分列展示；
          pending/rejected 的成交日为空。
        </p>
        <DataTable
          :columns="orderColumns"
          :rows="orders"
          row-key="order_id"
          :max-height="420"
          dense
          empty-text="暂无委托"
        />
      </Panel>
    </template>
  </div>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: center;
  gap: var(--sp-16);
  margin-bottom: var(--sp-12);
  flex-wrap: wrap;
}
.page-head h1 { margin: 0; }
.page-head .toolbar { margin-left: auto; display: flex; align-items: center; gap: var(--sp-8); }
.acc-input { width: 220px; }
.date-input { width: 150px; }
.date-label { font-size: var(--fs-12); color: var(--color-text-dim); }
.mb { margin-bottom: var(--sp-16); }
.col-note { font-size: var(--fs-11); margin: 0 0 var(--sp-8); }
.col-note b { color: var(--color-text-dim); font-weight: 600; }

.acc-head {
  display: flex;
  align-items: baseline;
  gap: var(--sp-12);
  margin-bottom: var(--sp-12);
  flex-wrap: wrap;
  min-width: 0;
}
.acc-name { display: flex; align-items: baseline; gap: var(--sp-8); min-width: 0; }
.acc-name-text { font-size: var(--fs-16); font-weight: 650; }
.acc-id { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.acc-created { margin-left: auto; flex: none; }

.pnl-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--sp-16);
}

.missing-warn {
  display: flex;
  align-items: center;
  gap: var(--sp-8);
  margin-top: var(--sp-12);
  padding: var(--sp-8) var(--sp-12);
  border: 1px solid color-mix(in srgb, var(--color-warn) 40%, transparent);
  background: var(--color-warn-soft);
  border-radius: var(--r-6);
  font-size: var(--fs-12);
  color: var(--color-text-dim);
}
.missing-warn b { color: var(--color-text); }

@media (max-width: 1279px) {
  .pnl-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 767px) {
  .pnl-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
