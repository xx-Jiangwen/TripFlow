<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import {
  ArrowLeft,
  CalendarDays,
  ClipboardCopy,
  Download,
  FileText,
  Luggage,
  Map as MapIcon,
  MapPin,
  Printer,
  Trash2,
} from '@lucide/vue'
import { ApiError } from '../../api/client'
import {
  copyItineraryForNotes,
  downloadItineraryHtml,
  printItinerary,
} from '../../utils/itineraryExport'
import { groupTrips, lifecycleLabel } from '../../utils/trips'
import {
  savedTripExportArtifact,
  savedTripMapDays,
} from '../../utils/tripWorkspace'
import {
  tripsApi,
  type Day,
  type Item,
  type ItemPayload,
  type ItemType,
  type Trip,
  type TripDetail,
} from '../../utils/tripsApi'
import TripDocuments from './TripDocuments.vue'
import TripMap from './TripMap.vue'

interface TripForm {
  title: string
  destinations: string
  start_date: string
  end_date: string
  notes: string
}

interface DayForm {
  day_date: string
  notes: string
}

interface ItemForm {
  title: string
  item_type: ItemType
  start_time: string
  place_name: string
  address: string
  notes: string
}

const trips = ref<Trip[]>([])
const selected = ref<TripDetail | null>(null)
const loading = ref(true)
const actionBusy = ref(false)
const error = ref('')
const savedOnly = ref(false)

const creatingTrip = ref(false)
const editingTrip = ref(false)
const confirmDeleteTrip = ref(false)
const listDeleteTripId = ref<string | null>(null)
const newTrip = reactive<TripForm>(blankTripForm())
const tripEditor = reactive<TripForm>(blankTripForm())

const addingDay = ref(false)
const editingDayId = ref<string | null>(null)
const deletingDayId = ref<string | null>(null)
const dayEditor = reactive<DayForm>({ day_date: '', notes: '' })

const itemDayId = ref<string | null>(null)
const editingItemId = ref<string | null>(null)
const deletingItemId = ref<string | null>(null)
const movingItemId = ref<string | null>(null)
const moveTargetDayId = ref('')
const itemEditor = reactive<ItemForm>(blankItemForm())

const showMap = ref(false)
const selectedMapDayIndex = ref(0)
const selectedMapStop = ref<number | null>(null)
const exportOpen = ref(false)
const exportBusy = ref<'print' | 'copy' | 'download' | null>(null)
const exportMessage = ref('')
const exportError = ref('')

const groupedTrips = computed(() => groupTrips(trips.value, savedOnly.value))
const itemsByDay = computed(() => {
  const map = new Map<string, Item[]>()
  for (const item of selected.value?.items || []) {
    map.set(item.day_id, [...(map.get(item.day_id) || []), item])
  }
  for (const items of map.values()) {
    items.sort((left, right) => (
      left.sort_order - right.sort_order || left.item_id.localeCompare(right.item_id)
    ))
  }
  return map
})
const mapDays = computed(() => (
  selected.value ? savedTripMapDays(selected.value) : []
))
const activeMapDay = computed(() => (
  mapDays.value[selectedMapDayIndex.value] || mapDays.value[0] || null
))

function blankTripForm(): TripForm {
  return { title: '', destinations: '', start_date: '', end_date: '', notes: '' }
}

function blankItemForm(): ItemForm {
  return { title: '', item_type: 'note', start_time: '', place_name: '', address: '', notes: '' }
}

function dateRange(trip: Trip): string {
  if (!trip.start_date && !trip.end_date) return '日期未定'
  return [trip.start_date, trip.end_date].filter(Boolean).join(' — ')
}

function errorText(exc: unknown, fallback: string): string {
  if (exc instanceof ApiError) {
    if (exc.status === 409) return `${fallback}：数据已被更新（版本冲突），请刷新后重试。`
    return exc.message || fallback
  }
  return exc instanceof Error && exc.message ? exc.message : fallback
}

function parseDestinations(value: string): string[] {
  return value
    .split(/[,，、\n]/)
    .map((part) => part.trim())
    .filter(Boolean)
}

function tripPayload(form: TripForm) {
  return {
    title: form.title.trim(),
    destinations: parseDestinations(form.destinations),
    start_date: form.start_date || null,
    end_date: form.end_date || null,
    notes: form.notes.trim() || null,
  }
}

function dayPayload(form: DayForm) {
  return {
    day_date: form.day_date || null,
    notes: form.notes.trim() || null,
  }
}

function itemPayload(form: ItemForm): ItemPayload {
  return {
    title: form.title.trim(),
    item_type: form.item_type,
    start_time: form.start_time || null,
    place_name: form.place_name.trim() || null,
    address: form.address.trim() || null,
    notes: form.notes.trim() || null,
  }
}

function resetDetailEditors() {
  editingTrip.value = false
  confirmDeleteTrip.value = false
  addingDay.value = false
  editingDayId.value = null
  deletingDayId.value = null
  itemDayId.value = null
  editingItemId.value = null
  deletingItemId.value = null
  movingItemId.value = null
  moveTargetDayId.value = ''
  showMap.value = false
  selectedMapDayIndex.value = 0
  selectedMapStop.value = null
  exportOpen.value = false
  exportMessage.value = ''
  exportError.value = ''
}

async function runAction(fallback: string, action: () => Promise<void>) {
  if (actionBusy.value) return
  actionBusy.value = true
  error.value = ''
  try {
    await action()
  } catch (exc) {
    error.value = errorText(exc, fallback)
  } finally {
    actionBusy.value = false
  }
}

async function refreshTrips() {
  trips.value = await tripsApi.list()
}

async function refreshSelected(tripId = selected.value?.trip_id) {
  if (!tripId) return
  selected.value = await tripsApi.get(tripId)
}

async function loadTrips() {
  loading.value = true
  error.value = ''
  try {
    await refreshTrips()
  } catch (exc) {
    error.value = errorText(exc, '行程加载失败')
  } finally {
    loading.value = false
  }
}

async function openTrip(trip: Trip) {
  listDeleteTripId.value = null
  loading.value = true
  error.value = ''
  try {
    selected.value = await tripsApi.get(trip.trip_id)
    resetDetailEditors()
  } catch (exc) {
    error.value = errorText(exc, '行程读取失败')
  } finally {
    loading.value = false
  }
}

function openCreateTrip() {
  Object.assign(newTrip, blankTripForm())
  creatingTrip.value = true
  error.value = ''
}

async function createTrip() {
  const payload = tripPayload(newTrip)
  if (!payload.title) {
    error.value = '请填写行程标题'
    return
  }
  await runAction('创建行程失败', async () => {
    const created = await tripsApi.create(payload)
    creatingTrip.value = false
    Object.assign(newTrip, blankTripForm())
    await refreshTrips()
    await refreshSelected(created.trip_id)
  })
}

function beginEditTrip() {
  if (!selected.value) return
  Object.assign(tripEditor, {
    title: selected.value.title,
    destinations: selected.value.destinations.join('、'),
    start_date: selected.value.start_date || '',
    end_date: selected.value.end_date || '',
    notes: selected.value.notes || '',
  })
  confirmDeleteTrip.value = false
  editingTrip.value = true
  error.value = ''
}

async function saveTrip() {
  if (!selected.value) return
  const payload = tripPayload(tripEditor)
  if (!payload.title) {
    error.value = '请填写行程标题'
    return
  }
  const tripId = selected.value.trip_id
  const version = selected.value.version
  await runAction('保存行程失败', async () => {
    await tripsApi.update(tripId, payload, version)
    editingTrip.value = false
    await refreshTrips()
    await refreshSelected(tripId)
  })
}

async function deleteTrip() {
  if (!selected.value || !confirmDeleteTrip.value) return
  const tripId = selected.value.trip_id
  const version = selected.value.version
  await runAction('删除行程失败', async () => {
    await tripsApi.remove(tripId, version)
    selected.value = null
    confirmDeleteTrip.value = false
    editingTrip.value = false
    await refreshTrips()
  })
}

function beginListDelete(trip: Trip) {
  if (actionBusy.value) return
  error.value = ''
  listDeleteTripId.value = trip.trip_id
}

function cancelListDelete() {
  if (actionBusy.value) return
  listDeleteTripId.value = null
}

async function confirmListDelete(trip: Trip) {
  if (actionBusy.value || listDeleteTripId.value !== trip.trip_id) return
  await runAction('删除行程失败', async () => {
    await tripsApi.remove(trip.trip_id, trip.version)
    if (selected.value?.trip_id === trip.trip_id) selected.value = null
    listDeleteTripId.value = null
    await refreshTrips()
  })
}

async function markEnded(trip: TripDetail) {
  if (trip.lifecycle_state === 'ended') return
  await runAction('操作失败', async () => {
    await tripsApi.end(trip.trip_id, trip.version)
    await refreshTrips()
    await refreshSelected(trip.trip_id)
  })
}

async function activateTrip(trip: TripDetail) {
  if (trip.lifecycle_state !== 'ended' && trip.status !== 'ended') return
  await runAction('操作失败', async () => {
    await tripsApi.activate(trip.trip_id, trip.version)
    await refreshTrips()
    await refreshSelected(trip.trip_id)
  })
}

function beginAddDay() {
  editingDayId.value = null
  deletingDayId.value = null
  Object.assign(dayEditor, { day_date: '', notes: '' })
  addingDay.value = true
}

function beginEditDay(day: Day) {
  addingDay.value = false
  deletingDayId.value = null
  editingDayId.value = day.day_id
  Object.assign(dayEditor, {
    day_date: day.day_date || '',
    notes: day.notes || '',
  })
}

function cancelDayEditor() {
  addingDay.value = false
  editingDayId.value = null
  Object.assign(dayEditor, { day_date: '', notes: '' })
}

async function saveDay(day?: Day) {
  if (!selected.value) return
  const tripId = selected.value.trip_id
  const payload = dayPayload(dayEditor)
  await runAction('保存日期失败', async () => {
    if (day) {
      await tripsApi.updateDay(tripId, day.day_id, payload, day.version)
    } else {
      await tripsApi.createDay(tripId, payload)
    }
    cancelDayEditor()
    await refreshSelected(tripId)
  })
}

async function deleteDay(day: Day) {
  if (!selected.value || deletingDayId.value !== day.day_id) return
  const tripId = selected.value.trip_id
  await runAction('删除日期失败', async () => {
    await tripsApi.removeDay(tripId, day.day_id, day.version)
    deletingDayId.value = null
    if (editingDayId.value === day.day_id) cancelDayEditor()
    await refreshSelected(tripId)
  })
}

function beginAddItem(dayId: string) {
  editingItemId.value = null
  deletingItemId.value = null
  itemDayId.value = dayId
  Object.assign(itemEditor, blankItemForm())
}

function beginEditItem(item: Item) {
  deletingItemId.value = null
  movingItemId.value = null
  editingItemId.value = item.item_id
  itemDayId.value = item.day_id
  Object.assign(itemEditor, {
    title: item.title,
    item_type: (item.item_type || 'note') as ItemType,
    start_time: item.start_time?.slice(0, 5) || '',
    place_name: item.place_name || '',
    address: item.address || '',
    notes: item.notes || '',
  })
}

function cancelItemEditor() {
  itemDayId.value = null
  editingItemId.value = null
  Object.assign(itemEditor, blankItemForm())
}

async function saveItem() {
  if (!selected.value || !itemDayId.value) return
  const payload = itemPayload(itemEditor)
  if (!payload.title) {
    error.value = '请填写项目名称'
    return
  }
  const tripId = selected.value.trip_id
  const dayId = itemDayId.value
  const existing = selected.value.items.find((item) => item.item_id === editingItemId.value)
  await runAction('保存项目失败', async () => {
    if (existing) {
      await tripsApi.updateItem(tripId, existing.item_id, payload, existing.version)
    } else {
      await tripsApi.createItem(tripId, dayId, payload)
    }
    cancelItemEditor()
    await refreshSelected(tripId)
  })
}

async function deleteItem(item: Item) {
  if (!selected.value || deletingItemId.value !== item.item_id) return
  const tripId = selected.value.trip_id
  await runAction('删除项目失败', async () => {
    await tripsApi.removeItem(tripId, item.item_id, item.version)
    deletingItemId.value = null
    if (editingItemId.value === item.item_id) cancelItemEditor()
    await refreshSelected(tripId)
  })
}

async function reorderItem(item: Item, targetIndex: number) {
  if (!selected.value) return
  const items = itemsByDay.value.get(item.day_id) || []
  const currentIndex = items.findIndex((entry) => entry.item_id === item.item_id)
  if (
    currentIndex < 0
    || targetIndex < 0
    || targetIndex >= items.length
    || targetIndex === currentIndex
  ) return
  const neighbor = items[targetIndex]
  if (isFixedFlight(item) || isFixedFlight(neighbor)) return
  const tripId = selected.value.trip_id
  await runAction('调整项目顺序失败', async () => {
    await tripsApi.reorderItem(tripId, item.item_id, {
      direction: targetIndex < currentIndex ? 'up' : 'down',
      neighbor_item_id: neighbor.item_id,
      expected_version: item.version,
      neighbor_expected_version: neighbor.version,
    })
    await refreshSelected(tripId)
    selectedMapStop.value = null
  })
}

function itemTimeLabel(item: Item) {
  const start = item.start_time?.slice(0, 5) || ''
  const end = item.end_time?.slice(0, 5) || ''
  if (start && end && start !== end) return `${start}–${end}`
  return start || '—'
}

function isFixedFlight(item: Item) {
  return /(?:^|[^A-Za-z0-9_:-])confirmed:flight(?=$|[^A-Za-z0-9_:-])/i.test(item.notes || '')
}

function canReorderItem(item: Item, targetIndex: number) {
  const items = itemsByDay.value.get(item.day_id) || []
  const neighbor = items[targetIndex]
  if (!neighbor) return false
  return !isFixedFlight(item) && !isFixedFlight(neighbor)
}

function beginMoveItem(item: Item) {
  if (isFixedFlight(item)) return
  deletingItemId.value = null
  editingItemId.value = null
  itemDayId.value = null
  movingItemId.value = item.item_id
  moveTargetDayId.value = selected.value?.days.find((day) => day.day_id !== item.day_id)?.day_id || ''
}

async function moveItem(item: Item) {
  if (isFixedFlight(item)) return
  if (!selected.value || !moveTargetDayId.value || moveTargetDayId.value === item.day_id) {
    error.value = '请选择另一个日期'
    return
  }
  const tripId = selected.value.trip_id
  const targetDayId = moveTargetDayId.value
  await runAction('移动项目失败', async () => {
    await tripsApi.moveItem(tripId, item.item_id, targetDayId)
    movingItemId.value = null
    moveTargetDayId.value = ''
    await refreshSelected(tripId)
  })
}

function toggleMap() {
  showMap.value = !showMap.value
  exportOpen.value = false
  exportMessage.value = ''
  exportError.value = ''
  if (showMap.value) {
    selectedMapDayIndex.value = Math.min(
      selectedMapDayIndex.value,
      Math.max(mapDays.value.length - 1, 0),
    )
    selectedMapStop.value = null
  }
}

function chooseMapDay(index: number) {
  selectedMapDayIndex.value = index
  selectedMapStop.value = null
}

function toggleExport() {
  exportOpen.value = !exportOpen.value
  if (exportOpen.value) showMap.value = false
  exportMessage.value = ''
  exportError.value = ''
}

async function runExport(kind: 'print' | 'copy' | 'download') {
  if (!selected.value || exportBusy.value) return
  const artifact = savedTripExportArtifact(selected.value)
  exportBusy.value = kind
  exportError.value = ''
  exportMessage.value = ''
  try {
    if (kind === 'print') {
      await printItinerary(artifact)
      exportMessage.value = '已打开打印窗口，可选择“另存为 PDF”。'
    } else if (kind === 'copy') {
      const result = await copyItineraryForNotes(artifact)
      exportMessage.value = result === 'rich'
        ? '已复制带格式的行程文本，可直接粘贴。'
        : '已复制纯文本行程，可直接粘贴。'
    } else {
      const filename = await downloadItineraryHtml(artifact)
      exportMessage.value = `已下载 ${filename}`
    }
  } catch (exc) {
    exportError.value = errorText(exc, '导出行程失败')
  } finally {
    exportBusy.value = null
  }
}

async function documentsChanged() {
  try {
    await refreshSelected()
  } catch (exc) {
    error.value = errorText(exc, '刷新行程资料数量失败')
  }
}

onMounted(loadTrips)
</script>

<template>
  <section class="trips-page">
    <header v-if="!selected" class="page-header">
      <div>
        <span>MY JOURNEYS</span>
        <h2>我的行程</h2>
        <p>已保存行程与对话草稿分开展示，可在这里创建和管理行程。</p>
      </div>
      <div class="page-actions">
        <button type="button" class="primary-button" @click="openCreateTrip">新建行程</button>
        <button
          type="button"
          class="filter-button"
          :class="{ active: savedOnly }"
          :aria-pressed="savedOnly"
          @click="savedOnly = !savedOnly"
        >{{ savedOnly ? '显示全部' : '只看已保存' }}</button>
      </div>
    </header>
    <header v-else class="page-header detail-header">
      <button type="button" class="back-button" @click="selected = null"><ArrowLeft :size="15" />全部行程</button>
      <div>
        <span>TRIP · {{ selected.destinations.join(' / ') || '未设目的地' }}</span>
        <h2>{{ selected.title }}</h2>
        <p>{{ dateRange(selected) }} · {{ selected.days.length }} 天</p>
        <div class="lifecycle-row">
          <span class="lifecycle-badge" :class="selected.lifecycle_state || 'planning'">{{ lifecycleLabel(selected.lifecycle_state) }}</span>
          <button v-if="selected.lifecycle_state !== 'ended'" type="button" class="quiet-button" :disabled="actionBusy" @click="markEnded(selected)">标记为已结束</button>
          <button v-if="selected.lifecycle_state === 'ended' || selected.status === 'ended'" type="button" class="quiet-button" :disabled="actionBusy" @click="activateTrip(selected)">恢复为进行中</button>
          <button type="button" class="quiet-button" :disabled="actionBusy" @click="beginEditTrip">编辑行程</button>
          <template v-if="!confirmDeleteTrip">
            <button type="button" class="quiet-button danger" :disabled="actionBusy" @click="confirmDeleteTrip = true">删除行程</button>
          </template>
          <template v-else>
            <button type="button" class="quiet-button danger" :disabled="actionBusy" @click="deleteTrip">确认删除</button>
            <button type="button" class="quiet-button" :disabled="actionBusy" @click="confirmDeleteTrip = false">取消</button>
          </template>
        </div>
      </div>
    </header>

    <div v-if="error" class="page-error">{{ error }}</div>

    <section v-if="selected" class="workspace-tools" aria-label="已保存行程工具">
      <div class="workspace-tools-copy">
        <strong>行程工具</strong>
        <span>地图与导出均读取已保存的日期、项目和坐标。</span>
      </div>
      <div class="workspace-tool-actions">
        <button
          type="button"
          class="quiet-button tool-button"
          :class="{ active: showMap }"
          :aria-pressed="showMap"
          @click="toggleMap"
        ><MapIcon :size="14" />地图</button>
        <div class="export-anchor">
          <button
            type="button"
            class="quiet-button tool-button"
            :class="{ active: exportOpen }"
            aria-haspopup="menu"
            :aria-expanded="exportOpen"
            @click="toggleExport"
          ><Download :size="14" />导出</button>
          <div v-if="exportOpen" class="saved-export-menu" role="menu" aria-label="导出已保存行程">
            <button type="button" role="menuitem" :disabled="exportBusy !== null" @click="runExport('print')">
              <Printer :size="14" />{{ exportBusy === 'print' ? '正在准备打印…' : '导出 PDF' }}
            </button>
            <button type="button" role="menuitem" :disabled="exportBusy !== null" @click="runExport('copy')">
              <ClipboardCopy :size="14" />{{ exportBusy === 'copy' ? '正在复制…' : '复制文本' }}
            </button>
            <button type="button" role="menuitem" :disabled="exportBusy !== null" @click="runExport('download')">
              <FileText :size="14" />{{ exportBusy === 'download' ? '正在下载…' : '下载 HTML' }}
            </button>
          </div>
        </div>
      </div>
      <p v-if="exportMessage" class="export-feedback" role="status">{{ exportMessage }}</p>
      <p v-if="exportError" class="export-feedback error" role="alert">{{ exportError }}</p>
    </section>

    <section v-if="selected && showMap" class="saved-map" aria-labelledby="saved-map-heading">
      <header>
        <div>
          <span>SAVED TRIP MAP</span>
          <h3 id="saved-map-heading">已保存行程地图</h3>
          <p>地点来自这份行程保存的项目坐标。</p>
        </div>
        <button type="button" class="quiet-button" @click="showMap = false">收起地图</button>
      </header>
      <div v-if="!mapDays.length" class="saved-map-empty">
        <MapIcon :size="22" />
        <strong>行程还是空的</strong>
        <span>先添加日期和带坐标的项目，再回到这里查看路线。</span>
      </div>
      <template v-else>
        <nav class="saved-map-days" aria-label="选择地图日期">
          <button
            v-for="(day, mapDayIndex) in mapDays"
            :key="day.dayId"
            type="button"
            :class="{ selected: activeMapDay?.dayId === day.dayId }"
            :aria-pressed="activeMapDay?.dayId === day.dayId"
            @click="chooseMapDay(mapDayIndex)"
          >
            {{ day.label }}
            <span>{{ day.stops.length }}</span>
          </button>
        </nav>
        <div v-if="activeMapDay && activeMapDay.stops.length" class="saved-map-canvas">
          <TripMap
            :stops="activeMapDay.stops"
            :selected-index="selectedMapStop"
            @select="selectedMapStop = $event"
          />
        </div>
        <div v-else class="saved-map-empty">
          <MapPin :size="22" />
          <strong>{{ activeMapDay?.itemCount ? '这一天的项目都没有完整坐标' : '这一天还没有安排项目' }}</strong>
          <span>{{ activeMapDay?.itemCount ? '无坐标项目不会显示在地图上，可在行程中编辑项目补充坐标。' : '添加项目后即可在这里查看地点。' }}</span>
        </div>
        <p v-if="activeMapDay && activeMapDay.stops.length && activeMapDay.missingCoordinateCount" class="saved-map-note">
          另有 {{ activeMapDay.missingCoordinateCount }} 个项目没有完整且有效的坐标，已在地图中忽略。
        </p>
      </template>
    </section>

    <form v-if="!selected && creatingTrip" class="editor-card" @submit.prevent="createTrip">
      <h3>新建行程</h3>
      <div class="form-grid">
        <label>
          <span>标题</span>
          <input v-model="newTrip.title" aria-label="行程标题" placeholder="例如：成都三日游" />
        </label>
        <label>
          <span>目的地（逗号或顿号分隔）</span>
          <input v-model="newTrip.destinations" aria-label="行程目的地" placeholder="成都、重庆" />
        </label>
        <label>
          <span>开始日期</span>
          <input v-model="newTrip.start_date" type="date" aria-label="开始日期" />
        </label>
        <label>
          <span>结束日期</span>
          <input v-model="newTrip.end_date" type="date" aria-label="结束日期" />
        </label>
        <label class="wide">
          <span>备注</span>
          <textarea v-model="newTrip.notes" rows="2" aria-label="行程备注" placeholder="可选" />
        </label>
      </div>
      <div class="form-actions">
        <button type="submit" class="primary-button" :disabled="actionBusy">创建行程</button>
        <button type="button" class="quiet-button" :disabled="actionBusy" @click="creatingTrip = false">取消</button>
      </div>
    </form>

    <form v-if="selected && editingTrip" class="editor-card" @submit.prevent="saveTrip">
      <h3>编辑行程</h3>
      <div class="form-grid">
        <label>
          <span>标题</span>
          <input v-model="tripEditor.title" aria-label="编辑行程标题" />
        </label>
        <label>
          <span>目的地（逗号或顿号分隔）</span>
          <input v-model="tripEditor.destinations" aria-label="编辑行程目的地" />
        </label>
        <label>
          <span>开始日期</span>
          <input v-model="tripEditor.start_date" type="date" aria-label="编辑开始日期" />
        </label>
        <label>
          <span>结束日期</span>
          <input v-model="tripEditor.end_date" type="date" aria-label="编辑结束日期" />
        </label>
        <label class="wide">
          <span>备注</span>
          <textarea v-model="tripEditor.notes" rows="2" aria-label="编辑行程备注" />
        </label>
      </div>
      <div class="form-actions">
        <button type="submit" class="primary-button" :disabled="actionBusy">保存行程</button>
        <button type="button" class="quiet-button" :disabled="actionBusy" @click="editingTrip = false">取消</button>
      </div>
    </form>

    <div v-if="loading" class="empty-state">正在读取行程…</div>

    <div v-else-if="!selected && !groupedTrips.saved.length && !groupedTrips.drafts.length" class="empty-state">
      <div><Luggage :size="24" /><p>还没有保存的行程。可以新建行程，或在对话中确认保存。</p></div>
    </div>
    <div v-else-if="!selected" class="trip-sections">
      <section v-if="groupedTrips.saved.length" class="trip-section">
        <header class="section-heading"><h3>已保存</h3><span>{{ groupedTrips.saved.length }}</span></header>
        <div class="trip-grid">
          <article
            v-for="trip in groupedTrips.saved"
            :key="trip.trip_id"
            class="trip-card"
            @click="openTrip(trip)"
          >
            <button type="button" class="trip-card-main" @click.stop="openTrip(trip)">
              <span class="trip-icon"><Luggage :size="16" /></span>
              <span class="trip-copy"><strong>{{ trip.title }}</strong><small>{{ trip.destinations.join(' · ') || '未设目的地' }}</small><em><CalendarDays :size="12" />{{ dateRange(trip) }}</em></span>
              <span class="version">{{ lifecycleLabel(trip.lifecycle_state) }} · v{{ trip.version }}</span>
            </button>
            <div class="trip-card-actions" @click.stop>
              <template v-if="listDeleteTripId !== trip.trip_id">
                <button
                  type="button"
                  class="trip-delete"
                  :aria-label="`删除行程 ${trip.title}`"
                  :title="`删除行程 ${trip.title}`"
                  :disabled="actionBusy"
                  @click.stop="beginListDelete(trip)"
                ><Trash2 :size="14" aria-hidden="true" /><span>删除</span></button>
              </template>
              <div v-else class="trip-delete-confirm" role="group" :aria-label="`确认删除行程 ${trip.title}`">
                <button
                  type="button"
                  class="trip-delete-confirmed"
                  :disabled="actionBusy"
                  @click.stop="confirmListDelete(trip)"
                >{{ actionBusy ? '正在删除…' : '确认删除' }}</button>
                <button
                  type="button"
                  class="trip-delete-cancel"
                  :disabled="actionBusy"
                  @click.stop="cancelListDelete"
                >取消</button>
              </div>
            </div>
          </article>
        </div>
      </section>
      <section v-if="groupedTrips.drafts.length" class="trip-section draft-section">
        <header class="section-heading">
          <h3>草稿 <span class="draft-badge">草稿 · 来自对话，尚未保存</span></h3>
          <span>{{ groupedTrips.drafts.length }}</span>
        </header>
        <p>这些行程只存在于对话中，确认保存前仍标记为草稿。</p>
        <div class="trip-grid">
          <article
            v-for="trip in groupedTrips.drafts"
            :key="trip.trip_id"
            class="trip-card draft-card"
            @click="openTrip(trip)"
          >
            <button type="button" class="trip-card-main" @click.stop="openTrip(trip)">
              <span class="trip-icon"><Luggage :size="16" /></span>
              <span class="trip-copy"><strong>{{ trip.title }}</strong><small>{{ trip.destinations.join(' · ') || '未设目的地' }}</small><em><CalendarDays :size="12" />{{ dateRange(trip) }}</em></span>
              <span class="version">{{ lifecycleLabel(trip.lifecycle_state) }} · v{{ trip.version }}</span>
            </button>
            <div class="trip-card-actions" @click.stop>
              <template v-if="listDeleteTripId !== trip.trip_id">
                <button
                  type="button"
                  class="trip-delete"
                  :aria-label="`删除行程 ${trip.title}`"
                  :title="`删除行程 ${trip.title}`"
                  :disabled="actionBusy"
                  @click.stop="beginListDelete(trip)"
                ><Trash2 :size="14" aria-hidden="true" /><span>删除</span></button>
              </template>
              <div v-else class="trip-delete-confirm" role="group" :aria-label="`确认删除行程 ${trip.title}`">
                <button
                  type="button"
                  class="trip-delete-confirmed"
                  :disabled="actionBusy"
                  @click.stop="confirmListDelete(trip)"
                >{{ actionBusy ? '正在删除…' : '确认删除' }}</button>
                <button
                  type="button"
                  class="trip-delete-cancel"
                  :disabled="actionBusy"
                  @click.stop="cancelListDelete"
                >取消</button>
              </div>
            </div>
          </article>
        </div>
      </section>
      <div v-if="savedOnly && !groupedTrips.saved.length" class="empty-state filtered-empty">
        <div><Luggage :size="24" /><p>还没有已保存的行程。</p></div>
      </div>
    </div>

    <div v-else class="trip-days">
      <div class="day-toolbar">
        <button type="button" class="secondary-button" :disabled="actionBusy" @click="beginAddDay">添加一天</button>
      </div>

      <form v-if="addingDay" class="editor-card compact" @submit.prevent="saveDay()">
        <h3>添加一天</h3>
        <div class="form-grid">
          <label>
            <span>日期</span>
            <input v-model="dayEditor.day_date" type="date" aria-label="新日期" />
          </label>
          <label class="wide">
            <span>备注</span>
            <input v-model="dayEditor.notes" aria-label="日期备注" placeholder="可选" />
          </label>
        </div>
        <div class="form-actions">
          <button type="submit" class="primary-button" :disabled="actionBusy">保存日期</button>
          <button type="button" class="quiet-button" :disabled="actionBusy" @click="cancelDayEditor">取消</button>
        </div>
      </form>

      <section v-for="day in selected.days" :key="day.day_id" class="day-card">
        <header class="day-header">
          <div><span>DAY {{ day.day_index }}</span><h3>{{ day.day_date || '日期未定' }}</h3><p v-if="day.notes">{{ day.notes }}</p></div>
          <div class="day-actions">
            <button type="button" class="quiet-button" :disabled="actionBusy" @click="beginEditDay(day)">编辑</button>
            <template v-if="deletingDayId !== day.day_id">
              <button type="button" class="quiet-button danger" :disabled="actionBusy" @click="deletingDayId = day.day_id">删除</button>
            </template>
            <template v-else>
              <button type="button" class="quiet-button danger" :disabled="actionBusy" @click="deleteDay(day)">确认删除</button>
              <button type="button" class="quiet-button" :disabled="actionBusy" @click="deletingDayId = null">取消</button>
            </template>
          </div>
        </header>

        <form v-if="editingDayId === day.day_id" class="inline-form" @submit.prevent="saveDay(day)">
          <input v-model="dayEditor.day_date" type="date" aria-label="编辑日期" />
          <input v-model="dayEditor.notes" aria-label="编辑日期备注" placeholder="备注" />
          <button type="submit" class="primary-button" :disabled="actionBusy">保存</button>
          <button type="button" class="quiet-button" :disabled="actionBusy" @click="cancelDayEditor">取消</button>
        </form>

        <ol v-if="itemsByDay.get(day.day_id)?.length">
          <li v-for="(item, itemIndex) in itemsByDay.get(day.day_id)" :key="item.item_id">
            <template v-if="editingItemId !== item.item_id">
              <div class="item-row">
                <time>{{ itemTimeLabel(item) }}</time>
                <div><strong>{{ item.title }}</strong><small>{{ [item.place_name, item.address, item.notes].filter(Boolean).join(' · ') }}</small></div>
                <MapPin v-if="item.lat != null && item.lng != null" :size="13" />
                <div class="item-actions">
                  <template v-if="!isFixedFlight(item)">
                    <button
                      type="button"
                      class="quiet-button sort-button"
                      :disabled="actionBusy || itemIndex === 0 || !canReorderItem(item, itemIndex - 1)"
                      :aria-label="`上移 ${item.title}`"
                      @click="reorderItem(item, itemIndex - 1)"
                    >上移</button>
                    <button
                      type="button"
                      class="quiet-button sort-button"
                      :disabled="actionBusy || itemIndex === (itemsByDay.get(day.day_id)?.length || 1) - 1 || !canReorderItem(item, itemIndex + 1)"
                      :aria-label="`下移 ${item.title}`"
                      @click="reorderItem(item, itemIndex + 1)"
                    >下移</button>
                  </template>
                  <button type="button" class="quiet-button" :disabled="actionBusy" @click="beginEditItem(item)">编辑</button>
                  <button v-if="!isFixedFlight(item)" type="button" class="quiet-button" :disabled="actionBusy || selected.days.length < 2" @click="beginMoveItem(item)">移动</button>
                  <template v-if="deletingItemId !== item.item_id">
                    <button type="button" class="quiet-button danger" :disabled="actionBusy" @click="deletingItemId = item.item_id">删除</button>
                  </template>
                  <template v-else>
                    <button type="button" class="quiet-button danger" :disabled="actionBusy" @click="deleteItem(item)">确认删除</button>
                    <button type="button" class="quiet-button" :disabled="actionBusy" @click="deletingItemId = null">取消</button>
                  </template>
                </div>
              </div>
              <form
                v-if="movingItemId === item.item_id"
                class="move-row"
                @submit.prevent="moveItem(item)"
              >
                <select v-model="moveTargetDayId" aria-label="目标日期">
                  <option value="" disabled>选择目标日期</option>
                  <option v-for="target in selected.days" :key="target.day_id" :value="target.day_id" :disabled="target.day_id === item.day_id">
                    DAY {{ target.day_index }} · {{ target.day_date || '日期未定' }}
                  </option>
                </select>
                <button type="submit" class="primary-button" :disabled="actionBusy">移动</button>
                <button type="button" class="quiet-button" :disabled="actionBusy" @click="movingItemId = null">取消</button>
              </form>
            </template>
            <form v-else class="item-editor" @submit.prevent="saveItem">
              <input v-model="itemEditor.title" aria-label="项目名称" placeholder="项目名称" />
              <select v-model="itemEditor.item_type" aria-label="项目类型">
                <option value="poi">景点</option>
                <option value="transport">交通</option>
                <option value="meal">餐饮</option>
                <option value="stay">住宿</option>
                <option value="note">备注</option>
              </select>
              <input v-model="itemEditor.start_time" type="time" aria-label="开始时间" />
              <input v-model="itemEditor.place_name" aria-label="地点" placeholder="地点" />
              <input v-model="itemEditor.address" aria-label="地址" placeholder="地址" />
              <input v-model="itemEditor.notes" aria-label="项目备注" placeholder="备注" />
              <div class="form-actions">
                <button type="submit" class="primary-button" :disabled="actionBusy">保存</button>
                <button type="button" class="quiet-button" :disabled="actionBusy" @click="cancelItemEditor">取消</button>
              </div>
            </form>
          </li>
        </ol>
        <p v-else class="no-items">这一天还没有安排。</p>

        <form v-if="editingItemId === null && itemDayId === day.day_id" class="item-editor" @submit.prevent="saveItem">
          <input v-model="itemEditor.title" aria-label="新项目名称" placeholder="项目名称" />
          <select v-model="itemEditor.item_type" aria-label="新项目类型">
            <option value="poi">景点</option>
            <option value="transport">交通</option>
            <option value="meal">餐饮</option>
            <option value="stay">住宿</option>
            <option value="note">备注</option>
          </select>
          <input v-model="itemEditor.start_time" type="time" aria-label="新项目开始时间" />
          <input v-model="itemEditor.place_name" aria-label="新项目地点" placeholder="地点" />
          <input v-model="itemEditor.address" aria-label="新项目地址" placeholder="地址" />
          <input v-model="itemEditor.notes" aria-label="新项目备注" placeholder="备注" />
          <div class="form-actions">
            <button type="submit" class="primary-button" :disabled="actionBusy">添加项目</button>
            <button type="button" class="quiet-button" :disabled="actionBusy" @click="cancelItemEditor">取消</button>
          </div>
        </form>
        <button
          v-else
          type="button"
          class="secondary-button add-item"
          :disabled="actionBusy"
          @click="beginAddItem(day.day_id)"
        >
          添加项目
        </button>
      </section>
    </div>

    <TripDocuments
      v-if="selected"
      :trip="selected"
      @changed="documentsChanged"
    />
  </section>
</template>

<style scoped>
.trips-page { height: 100%; overflow-y: auto; padding: 32px max(28px, calc((100% - 880px) / 2)); }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; margin-bottom: 22px; }
.page-header > div { min-width: 0; }
.page-header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .13em; }
h2 { margin: 7px 0 5px; font-size: 22px; font-weight: 500; }
.page-header p { margin: 0; color: var(--app-text-tertiary); font-size: 11px; }
.page-actions { display: flex; flex: none; align-items: center; gap: 8px; }
.filter-button, .quiet-button, .secondary-button { padding: 6px 10px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 11px; }
.filter-button:hover, .filter-button.active, .quiet-button:hover:not(:disabled), .secondary-button:hover:not(:disabled) { border-color: var(--app-brand-deep); color: var(--app-brand-deep); }
.primary-button { padding: 6px 11px; border: 1px solid var(--app-brand); border-radius: var(--app-radius-lg); background: var(--app-brand); color: #fff; font-size: 11px; }
.primary-button:hover:not(:disabled) { background: var(--app-brand-hover); }
.quiet-button.danger { color: var(--app-error); }
.quiet-button:disabled, .primary-button:disabled, .secondary-button:disabled { cursor: not-allowed; opacity: .45; }
.detail-header { display: grid; grid-template-columns: 110px 1fr; gap: 16px; }
.back-button { display: inline-flex; height: 30px; align-items: center; gap: 5px; justify-self: start; padding: 0 7px; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-secondary); font-size: 11px; }
.back-button:hover { background: var(--app-bg-hover); }
.page-error { margin-bottom: 14px; padding: 9px 11px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-error) 8%, var(--app-bg-card)); color: var(--app-error); font-size: 11px; }
.editor-card { margin-bottom: 16px; padding: 14px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.editor-card.compact { margin-bottom: 4px; }
.editor-card h3 { margin: 0 0 11px; font-size: 13px; font-weight: 600; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.form-grid label { display: grid; gap: 4px; color: var(--app-text-secondary); font-size: 10px; }
.form-grid label.wide { grid-column: 1 / -1; }
.form-grid input, .form-grid textarea, .inline-form input, .item-editor input, .item-editor select, .move-row select { min-width: 0; padding: 7px 8px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); color: var(--app-text-primary); font: inherit; font-size: 11px; }
.form-actions { display: flex; align-items: center; gap: 6px; margin-top: 10px; flex-wrap: wrap; }
.trip-sections { display: grid; gap: 24px; }
.trip-section { display: grid; gap: 10px; }
.section-heading { display: flex; align-items: center; justify-content: space-between; }
.section-heading h3 { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 13px; font-weight: 600; }
.section-heading > span { color: var(--app-text-tertiary); font-size: 10px; }
.draft-section > p { margin: -3px 0 2px; color: var(--app-text-tertiary); font-size: 10px; }
.draft-badge { padding: 3px 7px; border: 1px solid color-mix(in srgb, var(--app-brand-deep) 25%, var(--app-border)); border-radius: 999px; background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 9px; font-weight: 500; }
.trip-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.trip-card { display: grid; min-height: 108px; grid-template-columns: minmax(0, 1fr) auto; align-items: stretch; overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); text-align: left; cursor: pointer; }
.trip-card:hover { border-color: var(--app-border-solid); background: var(--app-bg-hover); }
.trip-card-main { display: flex; min-width: 0; align-items: flex-start; gap: 11px; padding: 13px; background: transparent; text-align: left; }
.trip-card-actions { display: flex; align-items: center; padding: 8px 9px; border-left: 1px solid var(--app-border-subtle); }
.trip-delete { display: inline-flex; min-height: 29px; align-items: center; gap: 4px; padding: 0 8px; border: 1px solid transparent; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-tertiary); font-size: 10px; }
.trip-delete:hover:not(:disabled) { border-color: color-mix(in srgb, var(--app-error) 25%, var(--app-border)); background: var(--app-bg-card); color: var(--app-error); }
.trip-delete-confirm { display: flex; align-items: center; gap: 4px; }
.trip-delete-confirm button { min-height: 29px; padding: 0 8px; border-radius: var(--app-radius-lg); font-size: 10px; white-space: nowrap; }
.trip-delete-confirmed { border: 1px solid var(--app-error); background: var(--app-error); color: #fff; }
.trip-delete-cancel { border: 1px solid var(--app-border); background: var(--app-bg-card); color: var(--app-text-secondary); }
.trip-delete:disabled, .trip-delete-confirm button:disabled { opacity: .5; cursor: not-allowed; }
.draft-card { border-style: dashed; }
.trip-icon { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: var(--app-radius-lg); background: var(--app-brand-soft); color: var(--app-brand-deep); }
.trip-copy { display: flex; min-width: 0; flex: 1; flex-direction: column; gap: 4px; }
.trip-copy strong { overflow: hidden; font-size: 13px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.trip-copy small, .trip-copy em { color: var(--app-text-tertiary); font-size: 10px; font-style: normal; }
.trip-copy em { display: flex; align-items: center; gap: 4px; margin-top: auto; }
.version { color: var(--app-text-tertiary); font: 9px var(--app-font-mono); }
.trip-days { display: grid; gap: 12px; }
.day-toolbar { display: flex; justify-content: flex-end; }
.workspace-tools { position: relative; display: grid; grid-template-columns: 1fr auto; align-items: center; gap: 8px 16px; margin-bottom: 12px; padding: 11px 13px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.workspace-tools-copy { display: grid; gap: 2px; }
.workspace-tools-copy strong { font-size: 12px; font-weight: 600; }
.workspace-tools-copy span { color: var(--app-text-tertiary); font-size: 10px; }
.workspace-tool-actions { display: flex; align-items: center; gap: 6px; }
.tool-button { display: inline-flex; align-items: center; gap: 5px; }
.tool-button.active { border-color: var(--app-brand-deep); background: var(--app-brand-soft); color: var(--app-brand-deep); }
.export-anchor { position: relative; }
.saved-export-menu { position: absolute; z-index: 40; top: calc(100% + 6px); right: 0; display: grid; min-width: 152px; padding: 5px; border: 1px solid var(--app-border); border-radius: 12px; background: var(--app-bg-card); box-shadow: var(--app-shadow-md); }
.saved-export-menu button { display: flex; align-items: center; gap: 7px; padding: 7px 8px; border-radius: 8px; color: var(--app-text-secondary); font-size: 11px; text-align: left; }
.saved-export-menu button:hover:not(:disabled) { background: var(--app-bg-hover); color: var(--app-text-primary); }
.saved-export-menu button:disabled { cursor: wait; opacity: .55; }
.export-feedback { grid-column: 1 / -1; margin: 0; color: #237a34; font-size: 10px; }
.export-feedback.error { color: var(--app-error); }
.saved-map { margin-bottom: 12px; overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.saved-map > header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 12px 13px; border-bottom: 1px solid var(--app-border-subtle); }
.saved-map header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .12em; }
.saved-map h3 { margin: 4px 0 2px; font-size: 13px; font-weight: 600; }
.saved-map header p { margin: 0; color: var(--app-text-tertiary); font-size: 10px; }
.saved-map-days { display: flex; gap: 5px; padding: 8px 10px; overflow-x: auto; border-bottom: 1px solid var(--app-border-subtle); background: var(--app-bg-content); scrollbar-width: none; }
.saved-map-days button { display: inline-flex; flex: none; align-items: center; gap: 6px; padding: 5px 8px; border: 1px solid var(--app-border); border-radius: 999px; background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 10px; }
.saved-map-days button.selected { border-color: var(--app-brand-deep); background: var(--app-brand-soft); color: var(--app-brand-deep); }
.saved-map-days button span { display: grid; min-width: 17px; height: 17px; place-items: center; border-radius: 50%; background: var(--app-bg-hover); font-size: 9px; }
.saved-map-canvas { height: 340px; }
.saved-map-canvas :deep(.trip-map) { height: 100%; }
.saved-map-empty { display: grid; min-height: 170px; place-content: center; justify-items: center; gap: 5px; padding: 24px; color: var(--app-text-tertiary); font-size: 11px; text-align: center; }
.saved-map-empty strong { color: var(--app-text-secondary); font-size: 12px; font-weight: 500; }
.saved-map-note { margin: 0; padding: 8px 12px; border-top: 1px solid var(--app-border-subtle); color: var(--app-text-tertiary); font-size: 10px; }
.day-card { padding: 14px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.day-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.day-card header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .1em; }
.day-card h3 { margin: 4px 0 0; font-size: 14px; font-weight: 600; }
.day-header p { margin: 4px 0 0; color: var(--app-text-tertiary); font-size: 11px; }
.day-actions, .item-actions { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.day-actions button, .item-actions button { padding: 4px 7px; font-size: 10px; }
.inline-form { display: flex; align-items: center; gap: 6px; margin-top: 10px; flex-wrap: wrap; }
.inline-form input:first-child { width: 135px; }
.inline-form input { flex: 1; min-width: 100px; }
ol { margin: 14px 0 0; padding: 0; list-style: none; }
li { padding: 9px 0; border-top: 1px solid var(--app-border-subtle); }
.item-row { display: flex; align-items: flex-start; gap: 11px; }
.item-row time { width: 42px; flex: none; color: var(--app-text-tertiary); font: 11px var(--app-font-mono); }
.item-row > div:not(.item-actions) { display: flex; min-width: 0; flex: 1; flex-direction: column; gap: 2px; }
.item-row strong { font-size: 12px; font-weight: 500; }
.item-row small { color: var(--app-text-tertiary); font-size: 10px; }
.item-actions { flex: none; }
.sort-button { color: var(--app-brand-deep); }
.item-editor { display: flex; align-items: center; gap: 6px; margin-top: 8px; flex-wrap: wrap; }
.item-editor input { width: 126px; flex: 1; min-width: 96px; }
.item-editor select { width: 78px; }
.item-editor .form-actions { margin-top: 0; }
.move-row { display: flex; align-items: center; gap: 6px; margin: 8px 0 0 53px; flex-wrap: wrap; }
.move-row select { flex: 1; min-width: 130px; }
.add-item { margin-top: 10px; }
.no-items { margin: 12px 0 0; color: var(--app-text-tertiary); font-size: 11px; }
.filtered-empty { margin-top: 4px; }
.lifecycle-row { display: flex; align-items: center; gap: 6px; margin-top: 8px; flex-wrap: wrap; }
.lifecycle-badge { padding: 2px 7px; border-radius: 999px; background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 9px; }
.lifecycle-badge.ongoing { background: color-mix(in srgb, #2f9e44 14%, var(--app-bg-card)); color: #237a34; }
.lifecycle-badge.ended { background: var(--app-bg-hover); color: var(--app-text-tertiary); }
@media (max-width: 680px) {
  .trips-page { padding: 24px 16px; }
  .trip-grid, .form-grid { grid-template-columns: 1fr; }
  .detail-header { grid-template-columns: 1fr; }
  .workspace-tools { grid-template-columns: 1fr; }
  .page-header:not(.detail-header) { gap: 12px; }
  .day-header, .item-row { align-items: flex-start; flex-direction: column; }
  .move-row { margin-left: 0; }
}
</style>
