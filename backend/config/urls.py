from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from supply_chain.import_views import import_commit, import_detail, import_preview, import_templates, imports_list
from supply_chain.auth_views import current_user, login, logout
from supply_chain.feed_views import feed_status
from supply_chain.agents.api import (
    agent_execution_detail, agent_execution_queue, agent_executions,
    agent_status, agent_tools, cancel_agent_execution_api,
    data_readiness as agent_data_readiness, disruption_workflow_handoff,
    disruption_workflow_queue, disruption_workflows,
)
from supply_chain.digital_twin import api as digital_twin_api
from supply_chain.predictive_evaluation_api import predictive_evaluation_detail, predictive_evaluations
from supply_chain.outcome_tracking import shipment_prediction_snapshots
from supply_chain.impact_outcome_views import disruption_impact_outcomes
from supply_chain.resilience_views import resilience_score
from supply_chain.organization_views import organizations, organization_memberships
from supply_chain.views import (
    AuditEventViewSet, DisruptionViewSet, InventoryMovementViewSet, InventoryViewSet,
    MaterialViewSet, NotificationDeliveryViewSet, PurchaseOrderLineViewSet, PurchaseOrderViewSet,
    ResponseActionViewSet,
    ResponsePlanViewSet, RiskAlertViewSet, RiskAssessmentViewSet, ShipmentViewSet,
    SupplierViewSet, WarehouseViewSet, health, overview, risk_assess,
    CarrierViewSet, DistributionDestinationViewSet, ShipmentLineViewSet,
    ShipmentMilestoneViewSet, ShipmentQualityRecordViewSet,
    SupplierCapacityViewSet, SupplierContractViewSet, SupplierMaterialViewSet,
    SupplierQuoteViewSet, SupplyChainLocationViewSet, WarehouseCapacityViewSet,
    predictive_risk, inventory_forecast, risk_calibration, risk_outcome_upsert, risk_policy, map_data,
)

router = DefaultRouter()
router.register("suppliers", SupplierViewSet)
router.register("supply-chain-locations", SupplyChainLocationViewSet)
router.register("supplier-materials", SupplierMaterialViewSet)
router.register("supplier-capacities", SupplierCapacityViewSet)
router.register("supplier-quotes", SupplierQuoteViewSet)
router.register("supplier-contracts", SupplierContractViewSet)
router.register("materials", MaterialViewSet)
router.register("warehouses", WarehouseViewSet)
router.register("warehouse-capacities", WarehouseCapacityViewSet)
router.register("distribution-destinations", DistributionDestinationViewSet)
router.register("carriers", CarrierViewSet)
router.register("inventory", InventoryViewSet)
router.register("inventory-movements", InventoryMovementViewSet)
router.register("purchase-orders", PurchaseOrderViewSet)
router.register("purchase-order-lines", PurchaseOrderLineViewSet)
router.register("response-plans", ResponsePlanViewSet)
router.register("response-actions", ResponseActionViewSet)
router.register("shipments", ShipmentViewSet)
router.register("shipment-lines", ShipmentLineViewSet)
router.register("shipment-milestones", ShipmentMilestoneViewSet)
router.register("shipment-quality-records", ShipmentQualityRecordViewSet)
router.register("disruptions", DisruptionViewSet)
router.register("audit-events", AuditEventViewSet)
router.register("risk/assessments", RiskAssessmentViewSet, basename="risk-assessment")
router.register("risk/alerts", RiskAlertViewSet, basename="risk-alert")
router.register("notifications", NotificationDeliveryViewSet, basename="notification-delivery")

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/login/", login, name="api-login"),
    path("api/auth/me/", current_user, name="api-current-user"),
    path("api/auth/logout/", logout, name="api-logout"),
    path("api/inventory/forecast/", inventory_forecast, name="inventory-forecast"),
    path("api/models/evaluations/", predictive_evaluations, name="predictive-evaluations"),
    path("api/models/evaluations/<uuid:evaluation_id>/", predictive_evaluation_detail, name="predictive-evaluation-detail"),
    path("api/ai/status/", agent_status, name="ai-status"),
    path("api/ai/data-readiness/", agent_data_readiness, name="ai-data-readiness"),
    path("api/ai/tools/", agent_tools, name="ai-tools"),
    path("api/ai/executions/", agent_executions, name="ai-executions"),
    path("api/ai/executions/queue/", agent_execution_queue, name="ai-execution-queue"),
    path("api/ai/executions/<uuid:execution_id>/", agent_execution_detail, name="ai-execution-detail"),
    path("api/ai/executions/<uuid:execution_id>/cancel/", cancel_agent_execution_api, name="ai-execution-cancel"),
    path("api/ai/disruption-workflows/", disruption_workflows, name="ai-disruption-workflows"),
    path("api/ai/disruption-workflows/queue/", disruption_workflow_queue, name="ai-disruption-workflow-queue"),
    path("api/ai/disruption-workflows/<uuid:execution_id>/handoff/", disruption_workflow_handoff, name="ai-disruption-workflow-handoff"),
    path("api/map/data/", map_data, name="map-data"),
    path("api/digital-twin/graph/", digital_twin_api.graph_snapshot, name="digital-twin-graph"),
    path("api/digital-twin/nodes/", digital_twin_api.graph_nodes, name="digital-twin-nodes"),
    path("api/digital-twin/edges/", digital_twin_api.graph_edges, name="digital-twin-edges"),
    path("api/digital-twin/entities/<str:entity_type>/<uuid:entity_id>/", digital_twin_api.entity_detail, name="digital-twin-entity"),
    path("api/digital-twin/geo/", digital_twin_api.geo_data, name="digital-twin-geo"),
    path("api/digital-twin/health/", digital_twin_api.health_overview, name="digital-twin-health"),
    path("api/digital-twin/impacts/<uuid:disruption_id>/", digital_twin_api.disruption_impact, name="digital-twin-impact"),
    path("api/digital-twin/dependencies/<str:entity_type>/<uuid:entity_id>/", digital_twin_api.affected_dependencies, name="digital-twin-dependencies"),
    path("api/digital-twin/sync/status/", digital_twin_api.sync_status, name="digital-twin-sync-status"),
    path("api/digital-twin/changes/", digital_twin_api.changes_since, name="digital-twin-changes"),
    path("api/digital-twin/simulations/", digital_twin_api.simulations, name="digital-twin-simulations"),
    path("api/digital-twin/simulations/<uuid:simulation_id>/", digital_twin_api.simulation_detail, name="digital-twin-simulation-detail"),
    path("api/", include(router.urls)),
    path("api/imports/templates/", import_templates, name="import-templates"),
    path("api/feeds/status/", feed_status, name="feed-status"),
    path("api/imports/preview/", import_preview, name="import-preview"),
    path("api/imports/<uuid:batch_id>/commit/", import_commit, name="import-commit"),
    path("api/imports/<uuid:batch_id>/", import_detail, name="import-detail"),
    path("api/imports/", imports_list, name="imports-list"),
    path("api/overview/", overview, name="overview"),
    path("api/risk/assess/", risk_assess, name="risk-assess"),
    path("api/risk/policy/", risk_policy, name="risk-policy"),
    path("api/risk/outcomes/", risk_outcome_upsert, name="risk-outcome-upsert"),
    path("api/digital-twin/impact-outcomes/", disruption_impact_outcomes, name="disruption-impact-outcomes"),
    path("api/resilience/score/", resilience_score, name="resilience-score"),
    path("api/organizations/", organizations, name="organizations"),
    path("api/organizations/memberships/", organization_memberships, name="organization-memberships"),
    path("api/risk/calibration/", risk_calibration, name="risk-calibration"),
    path("api/risk/predictive/", predictive_risk, name="risk-predictive"),
    path("api/risk/predictive/snapshots/", shipment_prediction_snapshots, name="shipment-prediction-snapshots"),
    path("api/health/", health, name="health"),
]

handler404 = "config.api_errors.api_not_found"
handler500 = "config.api_errors.api_server_error"
