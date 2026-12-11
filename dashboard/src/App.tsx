import { useState } from "react";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  ClipboardList,
  Clock,
  History,
  LayoutDashboard,
  Lock,
  MapPin,
  Unlock,
} from "lucide-react";
import { AnalyticsPanel } from "./components/AnalyticsPanel";
import { EventTimeline } from "./components/EventTimeline";
import { FailureRecoveryCenter } from "./components/FailureRecoveryCenter";
import { OrderManagement } from "./components/OrderManagement";
import { RestaurantMap } from "./components/RestaurantMap";
import { RobotTelemetry } from "./components/RobotTelemetry";
import { ScenarioHistoryPanel } from "./components/ScenarioHistoryPanel";
import { useButlerBridge } from "./hooks/useButlerBridge";

type NavSection =
  | "overview"
  | "map"
  | "telemetry"
  | "orders"
  | "timeline"
  | "recovery"
  | "analytics"
  | "audit";

export function App() {
  const [activeTab, setActiveTab] = useState<NavSection>("overview");
  const [readOnlyLocked, setReadOnlyLocked] = useState(false);

  const {
    wsConnected,
    rosConnected,
    orchestratorConnected,
    health,
    status,
    events,
    pose,
    path,
    mapData,
    config,
    auditOrders,
    auditAnalytics,
    auditDiagnostics,
    scenarios,
    lastCommandFeedback,
    sendCommand,
    recordScenarioReport,
    refreshAuditData,
  } = useButlerBridge();

  const navItems: {
    id: NavSection;
    label: string;
    icon: JSX.Element;
    badge?: string | number;
  }[] = [
    { id: "overview", label: "Command Overview", icon: <LayoutDashboard size={16} /> },
    { id: "map", label: "Live Restaurant Map", icon: <MapPin size={16} /> },
    { id: "telemetry", label: "Robot Telemetry", icon: <Activity size={16} /> },
    {
      id: "orders",
      label: "Order Management",
      icon: <ClipboardList size={16} />,
      badge: status?.pending_orders_count ? `+${status.pending_orders_count}` : undefined,
    },
    {
      id: "timeline",
      label: "Event Timeline",
      icon: <Clock size={16} />,
      badge: events.length || undefined,
    },
    {
      id: "recovery",
      label: "Failure & Recovery",
      icon: <AlertTriangle size={16} />,
      badge: status?.state === "error" ? "ERR" : undefined,
    },
    { id: "analytics", label: "Analytics", icon: <BarChart3 size={16} /> },
    {
      id: "audit",
      label: "Audit & Replay",
      icon: <History size={16} />,
      badge: scenarios.length || undefined,
    },
  ];

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand-lockup">
          <div className="brand-mark mono">FDR</div>
          <div>
            <div className="brand-title">French Door Robotics</div>
            <div className="brand-subtitle">Autonomous Delivery Ops</div>
          </div>
        </div>

        <div className="nav-section-label">Operations Console</div>
        <nav className="nav-list">
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              aria-current={activeTab === item.id ? "page" : undefined}
              className={`nav-item ${activeTab === item.id ? "active" : ""}`}
              onClick={() => setActiveTab(item.id)}
            >
              <span className="nav-item-left">
                {item.icon}
                <span>{item.label}</span>
              </span>
              {item.badge !== undefined && (
                <span className="nav-badge mono">{item.badge}</span>
              )}
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div>
            Source of Truth: <span className="mono">butler_orchestrator</span>
          </div>
          <div>
            Disconnecting UI never interrupts autonomous Nav2 missions.
          </div>
        </div>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <div>
            <h1 className="topbar-title">
              French Door Robotics — Live Operations Command Center
            </h1>
            <div className="topbar-sub">
              ROS 2 Humble · Gazebo Restaurant Simulation &amp; Nav2 Orchestrator Monitor
            </div>
          </div>

          <div className="topbar-pills">
            <span className={`pill ${wsConnected ? "pill-sage" : "pill-crimson"}`}>
              <span className="dot" />
              WS: {wsConnected ? "Live" : "Reconnecting"}
            </span>
            <span className={`pill ${rosConnected ? "pill-sage" : "pill-muted"}`}>
              <span className="dot" />
              ROS 2: {rosConnected ? "Active" : "Disconnected"}
            </span>
            <span
              className={`pill ${orchestratorConnected ? "pill-sage" : "pill-gold"}`}
            >
              <span className="dot" />
              Orchestrator: {orchestratorConnected ? "Online" : "Unavailable"}
            </span>
            <button
              type="button"
              className={`btn ${readOnlyLocked ? "btn-gold" : ""}`}
              onClick={() => setReadOnlyLocked((v) => !v)}
            >
              {readOnlyLocked ? <Lock size={14} /> : <Unlock size={14} />}
              {readOnlyLocked ? "Read-Only Locked" : "Operator Controls Active"}
            </button>
          </div>
        </header>

        <main className="content-wrap">
          {!orchestratorConnected && (
            <div className="alert alert-gold">
              <span>
                <strong>Passive Bridge Notice:</strong> Waiting for live{" "}
                <span className="mono">/butler/status</span> frames from{" "}
                <span className="mono">butler_orchestrator_node</span>. Unreceived fields
                explicitly render as <span className="mono">Unavailable</span>.
              </span>
            </div>
          )}

          {activeTab === "overview" && (
            <>
              <div className="grid-overview">
                <RestaurantMap
                  mapData={mapData}
                  config={config}
                  status={status}
                  pose={pose}
                  path={path}
                />
                <RobotTelemetry
                  status={status}
                  pose={pose}
                  health={health}
                  wsConnected={wsConnected}
                />
              </div>

              <OrderManagement
                status={status}
                config={config}
                events={events}
                readOnlyLocked={readOnlyLocked}
                lastCommandFeedback={lastCommandFeedback}
                sendCommand={sendCommand}
              />

              <FailureRecoveryCenter
                status={status}
                readOnlyLocked={readOnlyLocked}
                sendCommand={sendCommand}
              />

              <div className="grid-2">
                <EventTimeline events={events} />
                <AnalyticsPanel
                  status={status}
                  events={events}
                  auditAnalytics={auditAnalytics}
                  auditOrders={auditOrders}
                />
              </div>

              <ScenarioHistoryPanel
                scenarios={scenarios}
                auditOrders={auditOrders}
                diagnostics={auditDiagnostics}
                readOnlyLocked={readOnlyLocked}
                onRefresh={refreshAuditData}
                onRecordScenarioReport={recordScenarioReport}
              />
            </>
          )}

          {activeTab === "map" && (
            <RestaurantMap
              mapData={mapData}
              config={config}
              status={status}
              pose={pose}
              path={path}
            />
          )}

          {activeTab === "telemetry" && (
            <RobotTelemetry
              status={status}
              pose={pose}
              health={health}
              wsConnected={wsConnected}
            />
          )}

          {activeTab === "orders" && (
            <OrderManagement
              status={status}
              config={config}
              events={events}
              readOnlyLocked={readOnlyLocked}
              lastCommandFeedback={lastCommandFeedback}
              sendCommand={sendCommand}
            />
          )}

          {activeTab === "timeline" && <EventTimeline events={events} />}

          {activeTab === "recovery" && (
            <FailureRecoveryCenter
              status={status}
              readOnlyLocked={readOnlyLocked}
              sendCommand={sendCommand}
            />
          )}

          {activeTab === "analytics" && (
            <AnalyticsPanel
              status={status}
              events={events}
              auditAnalytics={auditAnalytics}
              auditOrders={auditOrders}
            />
          )}

          {activeTab === "audit" && (
            <ScenarioHistoryPanel
              scenarios={scenarios}
              auditOrders={auditOrders}
              diagnostics={auditDiagnostics}
              readOnlyLocked={readOnlyLocked}
              onRefresh={refreshAuditData}
              onRecordScenarioReport={recordScenarioReport}
            />
          )}
        </main>
      </div>
    </div>
  );
}
