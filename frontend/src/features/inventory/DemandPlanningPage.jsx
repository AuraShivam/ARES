import { useEffect, useMemo, useRef, useState } from 'react'
import { formatDate, formatNumber } from '../../lib/format.js'
import { StatusBadge } from '../records/DataTable.jsx'

function Metric({ title, value, note, tone = 'teal' }) {
  return <article className="metric-card">
    <div className="metric-top"><span>{title}</span><span className={`metric-icon ${tone}`}>⌁</span></div>
    <strong>{value}</strong>
    <small>{note}</small>
  </article>
}

function toPoint(value, index, count, min, max) {
  const range = Math.max(1, max - min)
  return `${30 + (index / Math.max(1, count - 1)) * 740},${190 - ((value - min) / range) * 155}`
}

function DemandChart({ historical, forecast, unit }) {
  const points = [
    ...(historical || []).map((item) => ({ ...item, date: item.date, value: Number(item.actual_consumption || 0), type: 'actual' })),
    ...(forecast || []).map((item) => ({ ...item, date: item.date, value: Number(item.forecast_consumption || 0), type: 'forecast' })),
  ]
  if (!points.length) return <div className="demand-chart-empty">Select a material with dated issue history to view daily actual and forecast demand.</div>
  const max = Math.max(1, ...points.map((item) => Math.max(item.value, Number(item.tree_spread_high || item.value))))
  const barWidth = Math.max(1, Math.min(8, 740 / points.length - 2))
  return <div className="demand-chart-wrap">
    <div className="demand-chart-legend"><span><i className="actual" />Actual consumption</span><span><i className="forecast" />Forecast consumption</span><span><i className="spread" />Tree spread · uncalibrated</span><small>Units: {unit}</small></div>
    <svg className="demand-chart" viewBox="0 0 800 220" role="img" aria-label="Daily actual and forecast material consumption">
      <title>Daily demand history and forecast</title>
      {[0, 1, 2, 3].map((line) => <line key={line} x1="30" x2="770" y1={35 + line * 50} y2={35 + line * 50} className="demand-chart-grid" />)}
      {points.map((item, index) => {
        if (item.type !== 'forecast' || item.tree_spread_low == null || item.tree_spread_high == null) return null
        const x = 30 + (index / Math.max(1, points.length - 1)) * 740
        const high = 190 - (Number(item.tree_spread_high) / max) * 155
        const low = 190 - (Number(item.tree_spread_low) / max) * 155
        return <g key={`spread-${item.date}`} className="demand-spread"><line x1={x} x2={x} y1={high} y2={low} /><line x1={x - 2} x2={x + 2} y1={high} y2={high} /><line x1={x - 2} x2={x + 2} y1={low} y2={low}><title>{`${item.date}: random-forest tree spread ${formatNumber(item.tree_spread_low)}–${formatNumber(item.tree_spread_high)} ${unit}; not a calibrated interval`}</title></line></g>
      })}
      {points.map((item, index) => {
        const x = 30 + (index / Math.max(1, points.length - 1)) * 740 - barWidth / 2
        const height = (item.value / max) * 155
        return <rect key={`${item.type}-${item.date}`} x={x} y={190 - height} width={barWidth} height={height} rx="1" className={item.type === 'actual' ? 'demand-bar-actual' : 'demand-bar-forecast'}>
          <title>{`${item.date}: ${formatNumber(item.value)} ${unit} ${item.type === 'actual' ? 'actual' : 'forecast'}${item.tree_spread_low == null ? '' : `; tree spread ${formatNumber(item.tree_spread_low)}–${formatNumber(item.tree_spread_high)}, uncalibrated`}`}</title>
        </rect>
      })}
      <line x1="30" x2="770" y1="190" y2="190" className="demand-chart-axis" />
      {points[0] && <text x="30" y="212" className="demand-chart-label">{formatDate(points[0].date)}</text>}
      {points.length > 1 && <text x="770" y="212" textAnchor="end" className="demand-chart-label">{formatDate(points[points.length - 1].date)}</text>}
    </svg>
  </div>
}

function InventoryChart({ projection, unit }) {
  if (!projection?.length) return <div className="demand-chart-empty">Inventory projection is unavailable until a material forecast can be built.</div>
  const balances = projection.map((item) => Number(item.projected_closing_inventory || 0))
  const min = Math.min(0, ...balances)
  const max = Math.max(1, ...balances, ...projection.map((item) => Number(item.reorder_point || 0)), ...projection.map((item) => Number(item.safety_stock || 0)))
  const line = balances.map((value, index) => toPoint(value, index, balances.length, min, max)).join(' ')
  const reorderY = 190 - ((Number(projection[0].reorder_point || 0) - min) / Math.max(1, max - min)) * 155
  const safetyY = 190 - ((Number(projection[0].safety_stock || 0) - min) / Math.max(1, max - min)) * 155
  return <div className="demand-chart-wrap">
    <div className="demand-chart-legend"><span><i className="stock" />Projected closing stock</span><span><i className="reorder" />Reorder point</span><span><i className="safety" />Safety stock</span><small>Units: {unit}</small></div>
    <svg className="demand-chart" viewBox="0 0 800 220" role="img" aria-label="Daily projected inventory with reorder and safety stock thresholds">
      <title>Daily projected inventory and planning thresholds</title>
      {[0, 1, 2, 3].map((row) => <line key={row} x1="30" x2="770" y1={35 + row * 50} y2={35 + row * 50} className="demand-chart-grid" />)}
      <line x1="30" x2="770" y1={reorderY} y2={reorderY} className="demand-threshold-reorder" />
      <line x1="30" x2="770" y1={safetyY} y2={safetyY} className="demand-threshold-safety" />
      <polyline points={line} className="demand-stock-line" />
      {projection.map((item, index) => <circle key={item.date} cx={30 + (index / Math.max(1, balances.length - 1)) * 740} cy={190 - ((balances[index] - min) / Math.max(1, max - min)) * 155} r="2.2" className="demand-stock-point"><title>{`${item.date}: ${formatNumber(balances[index])} ${unit} closing stock; ${formatNumber(item.confirmed_expected_receipts)} confirmed expected receipts`}</title></circle>)}
      <line x1="30" x2="770" y1="190" y2="190" className="demand-chart-axis" />
      <text x="30" y="212" className="demand-chart-label">{formatDate(projection[0].date)}</text>
      <text x="770" y="212" textAnchor="end" className="demand-chart-label">{formatDate(projection[projection.length - 1].date)}</text>
    </svg>
  </div>
}

function EvaluationPanel({ evaluation, selectedWarehouse }) {
  const [days, setDays] = useState('30')
  const scopeKey = selectedWarehouse ? 'warehouse' : 'network'
  const metrics = evaluation?.scope_metrics?.[scopeKey]
  const horizon = metrics?.horizons?.[days]
  const completed = evaluation?.status === 'completed' && metrics?.status === 'completed'
  return <section className="panel demand-panel">
    <div className="panel-heading demand-heading">
      <div><p className="eyebrow">CHRONOLOGICAL MODEL EVALUATION</p><h2>Forecast performance</h2><p>Rolling-origin metrics compare the active model with demand baselines. This is historical error, not a promise of future accuracy.</p></div>
      <label className="demand-horizon"><span>Evaluation horizon</span><select value={days} onChange={(event) => setDays(event.target.value)}>{[7, 30, 90].map((value) => <option value={value} key={value}>{value} days</option>)}</select></label>
    </div>
    {!evaluation
      ? <div className="risk-data-note">No evaluation has been saved for the current forecast model. Run a material-demand evaluation from AI Control Center → Model evaluation.</div>
      : <>
        <div className="demand-evaluation-heading"><StatusBadge value={completed ? 'completed' : 'insufficient_data'} /><span>{selectedWarehouse ? 'Warehouse scope' : 'Network scope'}</span><small>{evaluation.as_of_date ? `As of ${formatDate(evaluation.as_of_date)}` : ''} · {formatNumber(metrics?.eligible_rolling_fold_count)} eligible origins · {formatNumber(metrics?.eligible_material_count)} materials</small></div>
        {completed && horizon ? <div className="demand-evaluation-grid">
          <div className="demand-evaluation-total"><small>Actual demand</small><strong>{formatNumber(horizon.model.actual_total_units)}</strong><em>Across material-origin samples</em></div>
          <div className="demand-evaluation-total"><small>ARES forecast</small><strong>{formatNumber(horizon.model.forecast_total_units)}</strong><em>MAE {formatNumber(horizon.model.mae_units_per_material)} · RMSE {formatNumber(horizon.model.rmse_units_per_material)} · WAPE {formatNumber(horizon.model.wape_percent)}%</em></div>
          <div className="demand-evaluation-total"><small>Weekly seasonal naive</small><strong>{formatNumber(horizon.baselines?.weekly_seasonal_naive?.forecast_total_units)}</strong><em>WAPE {formatNumber(horizon.baselines?.weekly_seasonal_naive?.wape_percent)}%</em></div>
          <div className="demand-evaluation-total"><small>28-day moving average</small><strong>{formatNumber(horizon.baselines?.moving_average_28d?.forecast_total_units)}</strong><em>WAPE {formatNumber(horizon.baselines?.moving_average_28d?.wape_percent)}%</em></div>
        </div> : <div className="risk-data-note">{metrics?.reason || evaluation.metrics?.readiness?.reason || evaluation.error_message || 'Evaluation metrics are unavailable for this scope.'}</div>}
        {evaluation.created_at && <p className="risk-report-note">Evaluation saved {formatDate(evaluation.created_at)}. Model version: {evaluation.model_version}. Folds train only on movements both recorded and occurred by each origin.</p>}
      </>}
  </section>
}

export default function DemandPlanningPage({ data, loading, onQueryChange }) {
  const [horizon, setHorizon] = useState(30)
  const [warehouseId, setWarehouseId] = useState('')
  const [materialId, setMaterialId] = useState('')
  const autoLoaded = useRef('')
  const materials = data?.materials || []
  const selected = materials.find((item) => item.material_id === materialId) || materials[0]
  const summary = useMemo(() => ({
    reorder: materials.filter((item) => item.recommended_reorder_quantity > 0).length,
    stockouts: materials.filter((item) => item.days_until_stockout != null).length,
    idle: materials.filter((item) => item.possible_idle_inventory === true).length,
  }), [materials])

  useEffect(() => {
    if (!data || data.projection_included || !materials.length || materialId || !onQueryChange) return
    const first = materials[0]
    const key = `${warehouseId}:${first.material_id}:${horizon}`
    if (autoLoaded.current === key) return
    autoLoaded.current = key
    setMaterialId(first.material_id)
    onQueryChange({ warehouseId, materialId: first.material_id, horizon })
  }, [data, horizon, materialId, materials, onQueryChange, warehouseId])

  function updateQuery(next = {}) {
    const nextWarehouse = next.warehouseId ?? warehouseId
    const nextMaterial = next.materialId ?? materialId
    const nextHorizon = next.horizon ?? horizon
    setWarehouseId(nextWarehouse)
    setMaterialId(nextMaterial)
    setHorizon(nextHorizon)
    autoLoaded.current = `${nextWarehouse}:${nextMaterial}:${nextHorizon}`
    onQueryChange?.({ warehouseId: nextWarehouse, materialId: nextMaterial, horizon: nextHorizon })
  }

  const currentMaterial = materials.find((item) => item.material_id === materialId) || selected
  const evaluation = data?.latest_model_evaluation

  return <div className="demand-planning-page">
    <div className="metric-grid">
      <Metric title="Materials with forecasts" value={formatNumber(data?.materials_with_forecast)} note={`${formatNumber(data?.materials_total)} materials reviewed`} />
      <Metric title="Reorder reviews" value={formatNumber(summary.reorder)} note="Positive suggested quantities" tone="amber" />
      <Metric title="Projected stockouts" value={formatNumber(summary.stockouts)} note="Within the 90-day outlook" tone="red" />
      <Metric title="Possible idle stock" value={formatNumber(summary.idle)} note="No recorded usage in 90 days" tone="blue" />
    </div>

    <section className="panel demand-panel">
      <div className="panel-heading demand-heading">
        <div><p className="eyebrow">DEMAND FORECASTING · INVENTORY PLANNING</p><h2>Material demand outlook</h2><p>Forecasts use dated issue movements; current stock alone is not treated as demand history.</p></div>
        <div className="demand-filters">
          <label className="demand-horizon"><span>Warehouse scope</span><select value={warehouseId} onChange={(event) => updateQuery({ warehouseId: event.target.value })}>
            <option value="">All network</option>
            {(data?.filters?.warehouses || []).map((warehouse) => <option key={warehouse.id} value={warehouse.id}>{warehouse.code} · {warehouse.name}</option>)}
          </select></label>
          <label className="demand-horizon"><span>Material</span><select value={materialId} onChange={(event) => updateQuery({ materialId: event.target.value })}>
            <option value="">Select material</option>
            {(data?.filters?.materials || []).map((material) => <option key={material.id} value={material.id}>{material.sku} · {material.name}</option>)}
          </select></label>
          <label className="demand-horizon"><span>Forecast window</span><select value={horizon} onChange={(event) => updateQuery({ horizon: Number(event.target.value) })}>
            {[7, 30, 90].map((days) => <option value={days} key={days}>{days} days</option>)}
          </select></label>
        </div>
      </div>

      {!data && loading
        ? <div className="risk-empty">Building demand outlook…</div>
        : materials.length === 0
          ? <div className="risk-empty">Add materials and dated issue movements to begin planning.</div>
          : <>
            <div className="demand-visual-grid">
              <article className="demand-chart-card"><div className="demand-chart-title"><div><strong>Consumption outlook</strong><small>Recent actuals and the selected material forecast</small></div>{currentMaterial && <StatusBadge value={currentMaterial.forecast_available ? currentMaterial.model_confidence : 'insufficient_data'} />}</div><DemandChart historical={currentMaterial?.historical_daily} forecast={currentMaterial?.forecast_daily?.slice(0, horizon)} unit={currentMaterial?.unit || 'units'} /></article>
              <article className="demand-chart-card"><div className="demand-chart-title"><div><strong>Projected inventory</strong><small>Daily stock after forecast demand and dated receipts</small></div>{currentMaterial?.stockout_date && <span className="demand-stockout-date">Stockout · {formatDate(currentMaterial.stockout_date)}</span>}</div><InventoryChart projection={currentMaterial?.inventory_projection_daily} unit={currentMaterial?.unit || 'units'} /></article>
            </div>
            {currentMaterial && <article className="demand-material-card">
              <div className="demand-material-header">
                <div><strong>{currentMaterial.material_sku} · {currentMaterial.material_name}</strong><small>{currentMaterial.preferred_supplier || 'No preferred supplier'} · {currentMaterial.lead_time_days}-day lead time ({currentMaterial.lead_time_basis}) · {currentMaterial.history_coverage_days} history days</small></div>
                <StatusBadge value={currentMaterial.criticality} />
              </div>
              <div className="demand-metrics-row">
                <span><small>On hand</small><strong>{formatNumber(currentMaterial.on_hand)} {currentMaterial.unit}</strong><em>{currentMaterial.below_reorder_point ? 'At or below reorder point' : `Reorder point ${formatNumber(currentMaterial.reorder_point)}`}</em></span>
                <span><small>Forecast demand · {horizon} days</small><strong>{currentMaterial.forecast_available ? `${formatNumber(currentMaterial.forecast_units?.[String(horizon)])} ${currentMaterial.unit}` : 'History needed'}</strong><em>{currentMaterial.consumption_days} consumption days · {currentMaterial.model_confidence} data confidence</em></span>
                <span><small>Projected stockout</small><strong>{currentMaterial.stockout_date ? formatDate(currentMaterial.stockout_date) : currentMaterial.forecast_available ? 'Not in 90 days' : 'Unavailable'}</strong><em>{currentMaterial.days_until_stockout == null ? 'Includes dated expected supply' : `In ${currentMaterial.days_until_stockout} days`}</em></span>
                <span><small>Suggested reorder</small><strong>{currentMaterial.recommended_reorder_quantity == null ? 'Unavailable' : `${formatNumber(currentMaterial.recommended_reorder_quantity)} ${currentMaterial.unit}`}</strong><em>{currentMaterial.safety_stock_units == null ? 'Requires demand history' : `Safety stock ${formatNumber(currentMaterial.safety_stock_units)} ${currentMaterial.unit}`}</em></span>
              </div>
              <p className={`demand-recommendation ${currentMaterial.days_until_stockout != null && currentMaterial.days_until_stockout <= currentMaterial.lead_time_days ? 'is-urgent' : ''}`}>{currentMaterial.recommendation}</p>
              {currentMaterial.data_quality_warnings?.map((warning) => <p className="risk-data-note" role="status" key={warning}>{warning}</p>)}
              {currentMaterial.possible_idle_inventory && <p className="demand-idle-note">Possible idle inventory: no issue movements are recorded in the last 90 days. Verify movement history before treating this as obsolete stock.</p>}
              {currentMaterial.forecast_uncertainty?.warning && <p className="risk-report-note">Uncertainty: {currentMaterial.forecast_uncertainty.warning}</p>}
            </article>}
          </>}

      <p className="risk-report-note">{data?.method} {data?.limitations}</p>
    </section>

    <EvaluationPanel evaluation={evaluation} selectedWarehouse={warehouseId} />
  </div>
}
