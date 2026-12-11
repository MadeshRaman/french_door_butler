export interface Pose2D {
  x: number;
  y: number;
  yaw: number;
}

export interface RobotPose {
  x: number;
  y: number;
  yaw: number;
  covariance_xy: number;
  timestamp: number;
}

export interface PathPoint {
  x: number;
  y: number;
}

export interface MapPayload {
  width: number;
  height: number;
  resolution: number;
  origin: [number, number, number];
  image_base64: string;
  source: string;
}

export interface BridgeConfig {
  locations: Record<string, Pose2D>;
  tables: string[];
  kitchen_timeout_sec: number;
  table_timeout_sec: number;
  max_nav_retries: number;
}

export interface BridgeHealth {
  bridge_connected: boolean;
  ros_connected: boolean;
  orchestrator_connected: boolean;
  last_status_age_sec: number | null;
  pose_available: boolean;
  map_available: boolean;
  buffered_events: number;
}

export interface ButlerStats {
  total_orders: number;
  completed_orders: number;
  partially_completed_orders: number;
  cancelled_orders: number;
  failed_orders: number;
  tables_delivered: number;
  tables_cancelled: number;
  tables_timed_out: number;
  tables_skipped: number;
  kitchen_timeouts: number;
  kitchen_returns: number;
  manually_cleared_orders: number;
  home_returns: number;
}

export interface CompletedOrderSummary {
  order_id: string;
  status: string;
  delivered_tables: string[];
  cancelled_tables: string[];
  timed_out_tables: string[];
  skipped_tables: string[];
  return_destination: string | null;
  food_recovery_disposition: string | null;
}

export interface ButlerStatus {
  timestamp: number;
  state: string;
  goal_generation_id: number;
  timer_generation_id: number;
  current_order_id: string | null;
  current_order_status: string | null;
  current_target: string | null;
  has_food: boolean;
  error_reason: string;
  food_recovery_disposition: string | null;
  active_tables: string[];
  delivered_tables: string[];
  cancelled_tables: string[];
  timed_out_tables: string[];
  table_statuses: Record<string, string>;
  pending_orders_count: number;
  distance_remaining_m: number | null;
  require_confirmation: boolean;
  last_completed_order: CompletedOrderSummary | null;
  stats: ButlerStats;
}

export interface ButlerEvent {
  timestamp: number;
  event_type: string;
  state: string;
  order_id: string | null;
  target: string | null;
  goal_generation_id: number | null;
  details: Record<string, unknown>;
}

export interface CommandResultFeedback {
  ok: boolean;
  statusCode: number;
  message: string;
  timestamp: number;
}

export interface DurationSummary {
  count: number;
  avg_sec: number | null;
  max_sec: number | null;
  avg_display: string;
  max_display: string;
}

export interface AuditAnalytics {
  source: string;
  order_outcomes: {
    total: number;
    completed: number;
    partially_completed: number;
    cancelled: number;
    failed: number;
    in_progress: number;
  };
  table_outcomes: {
    delivered: number;
    cancelled: number;
    timed_out: number;
    skipped: number;
  };
  food_recovery: {
    kitchen_returns: number;
    manually_cleared_orders: number;
  };
  retries: {
    total: number;
    by_target: Record<string, number>;
  };
  durations: {
    total_order: DurationSummary;
    kitchen_nav: DurationSummary;
    table_nav: DurationSummary;
    return_nav: DurationSummary;
  };
  orchestrator_stats: ButlerStats | null;
  orchestrator_stats_timestamp: number | null;
}

export interface OrderAuditRecord {
  order_id: string;
  status: string;
  tables: string[];
  delivered_tables: string[];
  cancelled_tables: string[];
  timed_out_tables: string[];
  skipped_tables: string[];
  return_destination: string | null;
  food_recovery_disposition: string | null;
  error_reason: string | null;
  started_at: number | null;
  completed_at: number | null;
  retries_by_target: Record<string, number>;
  phase_durations_sec: {
    kitchen_nav: number | null;
    kitchen_wait: number | null;
    table_phases: Record<string, { nav_sec: number | null; wait_sec: number | null }>;
    return_to_kitchen_nav: number | null;
    return_home_nav: number | null;
    return_nav: number | null;
    total_duration: number | null;
  };
  milestones: ButlerEvent[];
}

export interface AuditDiagnostics {
  health: BridgeHealth;
  persistence: {
    db_path: string;
    db_ready: boolean;
    writer_alive: boolean;
    queue_depth: number;
    dropped_writes: number;
    last_db_error: string | null;
    total_persisted_events: number;
    total_persisted_orders: number;
    total_scenario_runs: number;
  };
  recent_alerts: ButlerEvent[];
}

export interface ScenarioRunRecord {
  id: number;
  run_group_id: string | null;
  scenario: string;
  variant: string;
  passed: boolean;
  started_at: number;
  ended_at: number;
  duration_sec: number;
  details: string;
  failure_reason: string | null;
  order_ids: string[];
  events: ButlerEvent[];
  recorded_at: number;
}
