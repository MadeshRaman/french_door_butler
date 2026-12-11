import { useCallback, useEffect, useRef, useState } from "react";
import type {
  AuditAnalytics,
  AuditDiagnostics,
  BridgeConfig,
  BridgeHealth,
  ButlerEvent,
  ButlerStatus,
  CommandResultFeedback,
  MapPayload,
  OrderAuditRecord,
  PathPoint,
  RobotPose,
  ScenarioRunRecord,
} from "../types";

export interface UseButlerBridgeResult {
  wsConnected: boolean;
  rosConnected: boolean;
  orchestratorConnected: boolean;
  health: BridgeHealth | null;
  status: ButlerStatus | null;
  events: ButlerEvent[];
  pose: RobotPose | null;
  path: PathPoint[];
  mapData: MapPayload | null;
  config: BridgeConfig | null;
  auditOrders: OrderAuditRecord[];
  auditAnalytics: AuditAnalytics | null;
  auditDiagnostics: AuditDiagnostics | null;
  scenarios: ScenarioRunRecord[];
  lastCommandFeedback: CommandResultFeedback | null;
  sendCommand: (
    endpoint: "/api/orders/submit" | "/api/orders/confirm" | "/api/orders/cancel" | "/api/orders/recover",
    payload: Record<string, unknown>
  ) => Promise<CommandResultFeedback>;
  recordScenarioReport: (payload: Record<string, unknown>) => Promise<CommandResultFeedback>;
  refreshMapAndConfig: () => Promise<void>;
  refreshAuditData: () => Promise<void>;
}

const MAX_EVENTS = 200;

export function useButlerBridge(): UseButlerBridgeResult {
  const [wsConnected, setWsConnected] = useState(false);
  const [rosConnected, setRosConnected] = useState(false);
  const [orchestratorConnected, setOrchestratorConnected] = useState(false);
  const [health, setHealth] = useState<BridgeHealth | null>(null);
  const [status, setStatus] = useState<ButlerStatus | null>(null);
  const [events, setEvents] = useState<ButlerEvent[]>([]);
  const [pose, setPose] = useState<RobotPose | null>(null);
  const [path, setPath] = useState<PathPoint[]>([]);
  const [mapData, setMapData] = useState<MapPayload | null>(null);
  const [config, setConfig] = useState<BridgeConfig | null>(null);
  const [auditOrders, setAuditOrders] = useState<OrderAuditRecord[]>([]);
  const [auditAnalytics, setAuditAnalytics] = useState<AuditAnalytics | null>(null);
  const [auditDiagnostics, setAuditDiagnostics] = useState<AuditDiagnostics | null>(null);
  const [scenarios, setScenarios] = useState<ScenarioRunRecord[]>([]);
  const [lastCommandFeedback, setLastCommandFeedback] =
    useState<CommandResultFeedback | null>(null);

  const reconnectAttemptRef = useRef(0);
  const wsRef = useRef<WebSocket | null>(null);

  const refreshMapAndConfig = useCallback(async () => {
    try {
      const [cfgRes, mapRes, healthRes] = await Promise.all([
        fetch("/api/config"),
        fetch("/api/map"),
        fetch("/api/health"),
      ]);
      if (cfgRes.ok) {
        setConfig((await cfgRes.json()) as BridgeConfig);
      }
      if (mapRes.ok) {
        setMapData((await mapRes.json()) as MapPayload);
      }
      if (healthRes.ok) {
        const h = (await healthRes.json()) as BridgeHealth;
        setHealth(h);
        setRosConnected(h.ros_connected);
        setOrchestratorConnected(h.orchestrator_connected);
      }
    } catch {
      // Passive fetch failures should never crash UI; WS reconnect handles recovery.
    }
  }, []);

  const refreshAuditData = useCallback(async () => {
    try {
      const [ordersRes, analyticsRes, diagRes, scenRes] = await Promise.all([
        fetch("/api/audit/orders?limit=30"),
        fetch("/api/audit/analytics"),
        fetch("/api/audit/diagnostics"),
        fetch("/api/scenarios?limit=50"),
      ]);
      if (ordersRes.ok) {
        const body = (await ordersRes.json()) as { orders?: OrderAuditRecord[] };
        if (Array.isArray(body.orders)) setAuditOrders(body.orders);
      }
      if (analyticsRes.ok) {
        setAuditAnalytics((await analyticsRes.json()) as AuditAnalytics);
      }
      if (diagRes.ok) {
        setAuditDiagnostics((await diagRes.json()) as AuditDiagnostics);
      }
      if (scenRes.ok) {
        const body = (await scenRes.json()) as { scenarios?: ScenarioRunRecord[] };
        if (Array.isArray(body.scenarios)) setScenarios(body.scenarios);
      }
    } catch {
      // Non-fatal; audit polling retries automatically.
    }
  }, []);

  useEffect(() => {
    void refreshMapAndConfig();
    void refreshAuditData();
    const healthTimer = window.setInterval(async () => {
      try {
        const res = await fetch("/api/health");
        if (res.ok) {
          const h = (await res.json()) as BridgeHealth;
          setHealth(h);
          setRosConnected(h.ros_connected);
          setOrchestratorConnected(h.orchestrator_connected);
        }
      } catch {
        setRosConnected(false);
        setOrchestratorConnected(false);
      }
    }, 3000);

    const auditTimer = window.setInterval(() => {
      void refreshAuditData();
    }, 5000);

    return () => {
      window.clearInterval(healthTimer);
      window.clearInterval(auditTimer);
    };
  }, [refreshMapAndConfig, refreshAuditData]);

  useEffect(() => {
    let closedByUnmount = false;
    let retryTimer: number | null = null;

    const connect = () => {
      if (closedByUnmount) return;
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = `${proto}//${window.location.host}/ws/live`;
      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        reconnectAttemptRef.current = 0;
        setWsConnected(true);
      };

      ws.onmessage = (evt) => {
        try {
          const msg = JSON.parse(evt.data as string) as {
            type: string;
            data: unknown;
          };
          if (msg.type === "snapshot") {
            const snap = msg.data as {
              status: ButlerStatus | null;
              events: ButlerEvent[];
              pose: RobotPose | null;
              path: PathPoint[];
              ros_connected: boolean;
              orchestrator_connected: boolean;
            };
            if (snap.status) setStatus(snap.status);
            if (Array.isArray(snap.events)) setEvents(snap.events.slice(-MAX_EVENTS));
            setPose(snap.pose ?? null);
            setPath(Array.isArray(snap.path) ? snap.path : []);
            setRosConnected(Boolean(snap.ros_connected));
            setOrchestratorConnected(Boolean(snap.orchestrator_connected));
          } else if (msg.type === "status") {
            setStatus(msg.data as ButlerStatus);
            setOrchestratorConnected(true);
          } else if (msg.type === "event") {
            const ev = msg.data as ButlerEvent;
            setEvents((prev) => [...prev.slice(-(MAX_EVENTS - 1)), ev]);
            if (
              ev.event_type === "ORDER_COMPLETED" ||
              ev.event_type === "ERROR_FOOD_ON_BOARD" ||
              ev.event_type === "RECOVERY_FOOD_CLEARED" ||
              ev.event_type === "NAV_GOAL_RETRYING"
            ) {
              void refreshAuditData();
            }
          } else if (msg.type === "scenario_recorded") {
            void refreshAuditData();
          } else if (msg.type === "pose") {
            setPose(msg.data as RobotPose);
          } else if (msg.type === "path") {
            setPath(Array.isArray(msg.data) ? (msg.data as PathPoint[]) : []);
          } else if (msg.type === "map_meta") {
            void refreshMapAndConfig();
          } else if (msg.type === "connection") {
            const c = msg.data as { ros_connected: boolean };
            setRosConnected(Boolean(c.ros_connected));
          } else if (msg.type === "heartbeat") {
            const h = msg.data as BridgeHealth;
            setHealth(h);
            setRosConnected(h.ros_connected);
            setOrchestratorConnected(h.orchestrator_connected);
          }
        } catch {
          // Ignore malformed frame
        }
      };

      ws.onclose = () => {
        setWsConnected(false);
        wsRef.current = null;
        if (closedByUnmount) return;
        const delayMs = Math.min(8000, 500 * Math.pow(2, reconnectAttemptRef.current));
        reconnectAttemptRef.current += 1;
        retryTimer = window.setTimeout(connect, delayMs);
      };

      ws.onerror = () => {
        ws.close();
      };
    };

    connect();

    return () => {
      closedByUnmount = true;
      if (retryTimer !== null) window.clearTimeout(retryTimer);
      if (wsRef.current) wsRef.current.close();
    };
  }, [refreshAuditData, refreshMapAndConfig]);

  const sendCommand = useCallback(
    async (
      endpoint:
        | "/api/orders/submit"
        | "/api/orders/confirm"
        | "/api/orders/cancel"
        | "/api/orders/recover",
      payload: Record<string, unknown>
    ): Promise<CommandResultFeedback> => {
      try {
        const res = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const body = (await res.json().catch(() => ({}))) as {
          accepted?: boolean;
          detail?: string;
          topic?: string;
        };
        const feedback: CommandResultFeedback = {
          ok: res.ok,
          statusCode: res.status,
          message: res.ok
            ? `HTTP ${res.status} published to ${body.topic ?? endpoint}`
            : `HTTP ${res.status}: ${body.detail ?? "Request rejected"}`,
          timestamp: Date.now(),
        };
        setLastCommandFeedback(feedback);
        return feedback;
      } catch (err) {
        const feedback: CommandResultFeedback = {
          ok: false,
          statusCode: 0,
          message: `Network error: ${err instanceof Error ? err.message : "bridge unreachable"}`,
          timestamp: Date.now(),
        };
        setLastCommandFeedback(feedback);
        return feedback;
      }
    },
    []
  );

  const recordScenarioReport = useCallback(
    async (payload: Record<string, unknown>): Promise<CommandResultFeedback> => {
      try {
        const res = await fetch("/api/scenarios/record", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const body = (await res.json().catch(() => ({}))) as {
          recorded?: number;
          detail?: string;
        };
        if (res.ok) {
          void refreshAuditData();
        }
        return {
          ok: res.ok,
          statusCode: res.status,
          message: res.ok
            ? `Recorded ${body.recorded ?? 0} scenario run(s) to SQLite audit store`
            : `HTTP ${res.status}: ${body.detail ?? "Failed to record scenario run"}`,
          timestamp: Date.now(),
        };
      } catch (err) {
        return {
          ok: false,
          statusCode: 0,
          message: `Network error: ${err instanceof Error ? err.message : "bridge unreachable"}`,
          timestamp: Date.now(),
        };
      }
    },
    [refreshAuditData]
  );

  return {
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
    refreshMapAndConfig,
    refreshAuditData,
  };
}
