import { useEffect, useState } from 'react'
import { request } from '../../lib/api.js'
import { formatDate, formatNumber } from '../../lib/format.js'
import { StatusBadge } from '../records/DataTable.jsx'

const COMPONENT_TITLES = {
  supplier_diversification: 'Supplier diversification',
  inventory_resilience: 'Inventory resilience',
  logistics_resilience: 'Logistics resilience',
  geographic_exposure: 'Geographic exposure',
  recovery_readiness: 'Recovery readiness',
}

export default function ResilienceScorePage({ report, loading, onRecord, saving }) {
  const [message, setMessage] = useState('')
  const [simulations, setSimulations] = useState([])
  const [simulationId, setSimulationId] = useState('')
  const [scenarioComparison, setScenarioComparison] = useState(null)
  const [comparisonLoading, setComparisonLoading] = useState(false)
  const [comparisonError, setComparisonError] = useState('')

  useEffect(() => {
    let active = true
    request('/digital-twin/simulations/?page=1&page_size=50')
      .then((payload) => { if (active) setSimulations(payload.results || []) })
      .catch(() => { if (active) setSimulations([]) })
    return () => { active = false }
  }, [])

  async function compareSimulation(value) {
    setSimulationId(value)
    setScenarioComparison(null)
    setComparisonError('')
    if (!value) return
    setComparisonLoading(true)
    try {
      const payload = await request(`/resilience/score/?simulation_id=${encodeURIComponent(value)}`)
      setScenarioComparison(payload.scenario_comparison || null)
    } catch (error) {
      setComparisonError(error.message || 'Could not load the simulation comparison.')
    } finally {
      setComparisonLoading(false)
    }
  }

  async function record() {
    setMessage('')
    try {
      const result = await onRecord()
      setMessage(result?.snapshot_id ? 'Score snapshot recorded.' : 'Could not record the score snapshot.')
    } catch (error) {
      setMessage(error.message || 'Could not record the score snapshot.')
    }
  }

  if (loading && !report) return <section className="panel"><p>Calculating resilience indicators…</p></section>
  if (!report) return <section className="panel"><p>Resilience score is unavailable. Refresh to try again.</p></section>

  const components = Object.values(report.components || {})
  return <div className="resilience-page">
    <section className="panel resilience-score-hero">
      <div>
        <p className="eyebrow">{report.label || 'OPERATIONAL RESILIENCE SCORE'}</p>
        <h2>{report.score == null ? 'Insufficient data' : `${report.score} / 100`}</h2>
        <p>{report.interpretation}</p>
      </div>
      <div className="resilience-score-actions">
        <StatusBadge value={report.status} />
        <button className="primary-button" type="button" onClick={record} disabled={saving}>{saving ? 'Recording…' : 'Record snapshot'}</button>
        <small>Data coverage {report.data_confidence_percent}% · {report.methodology_version}</small>
      </div>
    </section>

    {message && <p className="risk-data-note" role="status">{message}</p>}

    <section className="panel resilience-simulation-panel">
      <div className="panel-heading"><div><p className="eyebrow">BASELINE VS SIMULATION</p><h2>Compare a saved scenario</h2><p>Simulation values come from the deterministic what-if result and do not change the operational score or inventory.</p></div></div>
      <label htmlFor="resilience-simulation-select">Saved simulation</label>
      <select id="resilience-simulation-select" value={simulationId} onChange={(event) => compareSimulation(event.target.value)}>
        <option value="">Choose a simulation</option>
        {simulations.map((item) => <option key={item.id} value={item.id}>{item.scenario?.scenario_type?.replaceAll('_', ' ') || 'Scenario'} · {formatDate(item.created_at)}</option>)}
      </select>
      {comparisonLoading && <p>Comparing scenario…</p>}
      {comparisonError && <p className="resilience-missing" role="alert">{comparisonError}</p>}
      {scenarioComparison && <div className="resilience-scenario-comparison">
        <p><StatusBadge value={scenarioComparison.status} /> <strong>{scenarioComparison.scenario?.scenario_type?.replaceAll('_', ' ') || 'Scenario'}</strong> · simulated through {scenarioComparison.horizon_end || 'an unspecified horizon'}</p>
        <p>Operational overall score: <strong>{scenarioComparison.baseline_operational_score == null ? 'Insufficient data' : `${scenarioComparison.baseline_operational_score} / 100`}</strong></p>
        <div className="resilience-simulation-metrics">
          <article><span>Baseline inventory buffer</span><strong>{scenarioComparison.inventory_buffer_comparison?.baseline_score == null ? 'Insufficient data' : `${scenarioComparison.inventory_buffer_comparison.baseline_score}%`}</strong><small>{scenarioComparison.inventory_buffer_comparison?.baseline_materials_above_reorder_threshold ?? 0} materials above reorder threshold</small></article>
          <article><span>Simulated inventory buffer</span><strong>{scenarioComparison.inventory_buffer_comparison?.simulated_score == null ? 'Insufficient data' : `${scenarioComparison.inventory_buffer_comparison.simulated_score}%`}</strong><small>{scenarioComparison.inventory_buffer_comparison?.simulated_materials_above_reorder_threshold ?? 0} materials above reorder threshold</small></article>
        </div>
        <p>{scenarioComparison.simulated_overall_score_note}</p>
        {scenarioComparison.inventory_buffer_comparison?.materials?.map((item) => <div className="resilience-simulation-material" key={item.material_id}><strong>{item.sku} · {item.name}</strong><span>Reorder threshold {item.reorder_threshold} {item.unit}</span><span>Baseline {item.baseline_available} → simulated {item.simulated_available} {item.unit}</span></div>)}
        {scenarioComparison.data_gaps?.map((item, index) => <p className="resilience-missing" key={`${item.material_id}-${index}`}>{item.reason}</p>)}
      </div>}
      {!simulations.length && <p>No saved what-if simulations are available for this organization.</p>}
    </section>

    <section className="resilience-component-grid">
      {components.map((component) => <article className="panel resilience-component" key={component.key}>
        <div className="panel-heading">
          <div><p className="eyebrow">{component.weight_percent}% WEIGHT</p><h2>{COMPONENT_TITLES[component.key] || component.key}</h2></div>
          <StatusBadge value={component.status} />
        </div>
        <strong className="resilience-component-score">{component.score == null ? '—' : `${component.score}`}</strong>
        <small>Data coverage {component.data_coverage_percent}% · {component.evidence_coverage?.known_records ?? 0} / {component.evidence_coverage?.applicable_records ?? 0} records</small>
        {component.indicators && <dl className="resilience-indicators">{Object.entries(component.indicators).map(([key, value]) => <div key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{typeof value === 'number' ? formatNumber(value) : String(value)}</dd></div>)}</dl>}
        {component.missing_information?.map((item) => <p className="resilience-missing" key={item}>{item}</p>)}
      </article>)}
    </section>

    {report.missing_information?.length > 0 && <section className="panel resilience-missing-panel"><h2>Data gaps</h2><ul>{report.missing_information.map((item) => <li key={item}>{COMPONENT_TITLES[item] || item}: insufficient evidence</li>)}</ul></section>}

    <section className="panel resilience-history-panel">
      <div className="panel-heading"><div><p className="eyebrow">VERSIONED SNAPSHOTS</p><h2>Score history</h2></div></div>
      {(report.history || []).length === 0
        ? <p>No score snapshots recorded yet.</p>
        : <div className="resilience-history-list">{report.history.map((row) => <div key={row.id}><strong>{row.score == null ? 'Insufficient data' : `${row.score} / 100`}</strong><span>{row.methodology_version}</span><StatusBadge value={row.status} /><small>{formatDate(row.calculated_at)} · {row.data_confidence_percent}% coverage</small></div>)}</div>}
    </section>

    <section className="panel resilience-limitations"><h2>How to read this score</h2><ul>{report.limitations?.map((item) => <li key={item}>{item}</li>)}</ul></section>
  </div>
}
