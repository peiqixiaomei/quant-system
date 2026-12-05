<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api/client'
import type { PaperOrder, PaperOrdersResponse, PaperPosition } from '../api/types'
import { useAsync } from '../composables/useAsync'
import { fmtInt, fmtMoney } from '../design/format'
import Panel from '../components/ui/Panel.vue'
import Stat from '../components/ui/Stat.vue'
import DataTable from '../components/ui/DataTable.vue'
import type { Column } from '../components/ui/types'
import LoadingState from '../components/ui/LoadingState.vue'
import ErrorState from '../components/ui/ErrorState.vue'
import EmptyState from '../components/ui/EmptyState.vue'
import Badge from '../components/ui/Badge.vue'

/**
 * 模拟盘：只展示 /paper/accounts/{id}/orders 返回的事实字段。
 * 盈亏（P·L）接口不返回，本页不做估算（按最近收盘价算浮盈属业务计算），
 * 在盈亏位明确写「接口未提供」，并列入报告「后端缺口」。
 */
const accountId = ref('')
const submitted = ref('')

const detail = useAsync<PaperOrdersResponse>(() => api.paperOrders(submitted.value))

function load() {
  const id = accountId.value.trim()
  if (!id) return
  submitted.value = id
  detail.run()
}

const acc = computed(() => detail.data.value?.account ?? null)
const orders = computed<PaperOrder[]>(() => detail.data.value?.orders ?? [])
const trades = computed<PaperOrder[]>(() => detail.data.value?.trades ?? [])
const positions = computed<PaperPosition[]>(() => detail.data.value?.positions ?? [])

/**
 * trade_date 语义随状态变化：paper/ledger.py 的 fill_order 会用成交日覆盖
 * trade_date，所以 pending 行是决策日、filled 行是成交日。列名统一叫「日期」，
 * 由表头说明与状态列共同消歧，不把两种语义塞进一个「决策日」里。
 */
const orderColumns: Column<PaperOrder>[] = [
  { key: 'trade_date', label: '日期', mono: true, width: '110px' },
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

/** 成交表全是 filled 行，trade_date 即成交日，直接按事实命名。 */
const tradeColumns: Column<PaperOrder>[] = orderColumns.map((c) =>
  c.key === 'trade_date' ? { ...c, label: '成交日' } : c,
)

const positionColumns: Column<PaperPosition>[] = [
  { key: 'code', label: '代码', mono: true },
  { key: 'qty', label: '数量', align: 'right', format: (v) => fmtInt(v as number) },
  { key: 'avg_cost', label: '成本价', align: 'right', format: (v) => fmtMoney(v as number) },
]

const notFound = computed(() => detail.notFound.value)
const showEmptyPrompt = computed(() => !submitted.value)
</script>

<template>
  <div>
    <div class="page-head">
      <h1>模拟盘</h1>
      <form class="toolbar" @submit.prevent="load">
        <input v-model="accountId" type="text" placeholder="账户 id" class="acc-input" />
        <button type="submit" :disabled="!accountId.trim() || detail.status.value === 'loading'">
          查询账户
        </button>
      </form>
    </div>

    <div class="disclaimer mb">
      模拟盘账本为研究用途，非实盘交易；盈亏口径以接口返回为准，前端不做估算。
    </div>

    <EmptyState
      v-if="showEmptyPrompt"
      text="需要账户 id"
      hint="输入账户 id 后查询。业务库为空或账户不存在时后端返回 404。"
    />

    <LoadingState v-else-if="detail.status.value === 'loading'" />

    <EmptyState
      v-else-if="notFound"
      text="业务库暂无该账户"
      hint="后端 /paper/accounts/{id}/orders 返回 404：账户不存在或业务库为空。可用 paper.demo 写入演示账户。"
    />

    <ErrorState
      v-else-if="detail.status.value === 'error'"
      title="账户查询失败"
      :message="detail.error.value"
      retryable
      @retry="detail.run()"
    />

    <template v-else-if="acc">
      <Panel dense class="mb">
        <div class="acc-head">
          <div class="acc-name">
            <span class="acc-name-text">{{ acc.name }}</span>
            <span class="acc-id mono muted">{{ acc.account_id }}</span>
          </div>
          <span class="muted acc-created">创建于 {{ acc.created_at }}</span>
        </div>
        <div class="acc-row">
          <Stat label="现金" :value="fmtMoney(acc.cash)" unit="元" />
          <Stat label="持仓数" :value="fmtInt(positions.length)" unit="只" />
          <Stat label="委托数" :value="fmtInt(orders.length)" unit="笔" />
          <Stat label="成交数" :value="fmtInt(trades.length)" unit="笔" />
          <div class="pl-slot">
            <div class="pl-label">盈亏 P·L</div>
            <div class="pl-value">接口未提供</div>
            <div class="pl-hint">需 /paper/accounts/{id}/pnl</div>
          </div>
        </div>
      </Panel>

      <div class="grid cols-2 mb">
        <Panel title="持仓" :subtitle="`${positions.length} 只`">
          <DataTable
            :columns="positionColumns"
            :rows="positions"
            row-key="code"
            :max-height="320"
            dense
            empty-text="当前无持仓"
          />
        </Panel>

        <Panel title="成交" :subtitle="`${trades.length} 笔（status=filled）`">
          <DataTable
            :columns="tradeColumns"
            :rows="trades"
            row-key="order_id"
            :max-height="320"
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
          「日期」列随状态变化：<b>pending</b> 为决策日，<b>filled</b> 为成交日（撮合日）。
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
.page-head .toolbar { margin-left: auto; }
.acc-input { width: 240px; }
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
.acc-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr)) minmax(150px, 1.2fr);
  gap: var(--sp-16);
  align-items: start;
}
.pl-slot {
  border-left: 1px solid var(--color-line);
  padding-left: var(--sp-16);
}
.pl-label {
  font-size: var(--fs-11);
  color: var(--color-text-mute);
  text-transform: uppercase;
  letter-spacing: 0.4px;
}
.pl-value { font-size: var(--fs-16); color: var(--color-text-dim); font-weight: 600; margin-top: 2px; }
.pl-hint { font-size: var(--fs-11); color: var(--color-text-mute); margin-top: 2px; font-family: var(--font-mono); }

@media (max-width: 1279px) {
  .acc-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .pl-slot { border-left: 0; padding-left: 0; }
}
@media (max-width: 767px) {
  .acc-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
