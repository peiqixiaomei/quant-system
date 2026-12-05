<script setup lang="ts" generic="T extends Record<string, any>">
import { computed } from 'vue'
import { tone as toneOf, type Tone } from '../../design/format'
import type { Column } from './types'
import EmptyState from './EmptyState.vue'

const props = withDefaults(
  defineProps<{
    columns: Column<T>[]
    rows: T[]
    rowKey?: string
    maxHeight?: string | number
    dense?: boolean
    loading?: boolean
    emptyText?: string
  }>(),
  {
    rowKey: '',
    maxHeight: '480px',
    dense: false,
    loading: false,
    emptyText: '暂无数据',
  },
)

function cellText(col: Column<T>, row: T): string {
  const v = (row as Record<string, unknown>)[col.key]
  if (col.format) return col.format(v, row)
  if (v === null || v === undefined || v === '') return '—'
  return String(v)
}

function cellTone(col: Column<T>, row: T): Tone | '' {
  if (!col.tone) return ''
  if (col.tone !== 'up-down') return col.tone
  const v = (row as Record<string, unknown>)[col.key]
  return toneOf(typeof v === 'number' ? v : null)
}

function rowId(row: T, i: number): string | number {
  if (props.rowKey) {
    const v = (row as Record<string, unknown>)[props.rowKey]
    if (v !== undefined && v !== null) return String(v)
  }
  return i
}

const isEmpty = computed(() => !props.loading && props.rows.length === 0)
</script>

<template>
  <div
    class="dt-wrap"
    :style="{ maxHeight: typeof maxHeight === 'number' ? `${maxHeight}px` : maxHeight }"
  >
    <table class="dt" :class="{ dense }">
      <thead>
        <tr>
          <th
            v-for="col in columns"
            :key="col.key"
            :style="{ width: col.width, textAlign: col.align ?? 'left' }"
            :data-align="col.align ?? 'left'"
          >
            {{ col.label }}
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, i) in rows" :key="rowId(row, i)">
          <td
            v-for="col in columns"
            :key="col.key"
            :style="{ textAlign: col.align ?? 'left' }"
            :data-align="col.align ?? 'left'"
            :class="[cellTone(col, row), { num: col.align === 'right' || col.mono, mono: col.mono }]"
          >
            <slot :name="`cell-${col.key}`" :row="row" :value="(row as any)[col.key]">
              {{ cellText(col, row) }}
            </slot>
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="loading" class="dt-state">加载中…</div>
    <EmptyState v-else-if="isEmpty" :text="emptyText" compact>
      <template v-if="$slots.empty" #actions><slot name="empty" /></template>
    </EmptyState>
  </div>
</template>

<style scoped>
.dt-wrap {
  overflow: auto;
  border: 1px solid var(--color-line-soft);
  border-radius: var(--r-6);
  position: relative;
}
.dt {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  font-size: var(--fs-12);
}
.dt th {
  position: sticky;
  top: 0;
  z-index: var(--z-sticky);
  background: var(--color-panel-2);
  color: var(--color-text-dim);
  font-weight: 600;
  font-size: var(--fs-11);
  letter-spacing: 0.3px;
  text-align: left;
  padding: 7px 10px;
  border-bottom: 1px solid var(--color-line);
  white-space: nowrap;
}
.dt td {
  padding: 0 10px;
  height: var(--row-h);
  line-height: var(--row-h);
  border-bottom: 1px solid var(--color-line-soft);
  color: var(--color-text);
  white-space: nowrap;
}
.dt.dense td { height: var(--row-h-dense); line-height: var(--row-h-dense); }
.dt tbody tr:hover td { background: color-mix(in srgb, var(--color-accent) 6%, transparent); }
.dt tbody tr:last-child td { border-bottom: 0; }
.dt td[data-align='right'] { text-align: right; }
.dt td[data-align='center'] { text-align: center; }
.dt td.up { color: var(--color-up); }
.dt td.down { color: var(--color-down); }
.dt td.flat { color: var(--color-flat); }
.dt td.none { color: var(--color-text-dim); }
.dt-state { padding: var(--sp-24); text-align: center; color: var(--color-text-mute); }
</style>
