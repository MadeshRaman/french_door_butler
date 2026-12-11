import { useEffect, useRef } from "react";
import { Compass, MapPin } from "lucide-react";
import type { BridgeConfig, ButlerStatus, MapPayload, PathPoint, RobotPose } from "../types";

interface RestaurantMapProps {
  mapData: MapPayload | null;
  config: BridgeConfig | null;
  status: ButlerStatus | null;
  pose: RobotPose | null;
  path: PathPoint[];
}

const WAYPOINT_LABELS: Record<string, string> = {
  home: "Home Dock",
  kitchen: "Kitchen Pickup",
  table1: "T1",
  table2: "T2",
  table3: "T3",
};

export function RestaurantMap({
  mapData,
  config,
  status,
  pose,
  path,
}: RestaurantMapProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !mapData) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const img = new Image();
    img.onload = () => {
      canvas.width = mapData.width;
      canvas.height = mapData.height;
      ctx.drawImage(img, 0, 0, mapData.width, mapData.height);
      const frame = ctx.getImageData(0, 0, mapData.width, mapData.height);
      const px = frame.data;
      for (let i = 0; i < px.length; i += 4) {
        const lum = px[i];
        if (lum >= 230) {
          // Free space -> Warm Ivory (#FAF7F2)
          px[i] = 250;
          px[i + 1] = 247;
          px[i + 2] = 242;
        } else if (lum <= 60) {
          // Occupied wall / fixture -> Deep Espresso (#231B16)
          px[i] = 35;
          px[i + 1] = 27;
          px[i + 2] = 22;
        } else {
          // Unknown -> Soft Warm Stone (#EAE3D7)
          px[i] = 234;
          px[i + 1] = 227;
          px[i + 2] = 215;
        }
        px[i + 3] = 255;
      }
      ctx.putImageData(frame, 0, 0);
    };
    img.src = `data:image/png;base64,${mapData.image_base64}`;
  }, [mapData]);

  const toPixel = (wx: number, wy: number): { x: number; y: number } | null => {
    if (!mapData) return null;
    const [ox, oy] = mapData.origin;
    const res = mapData.resolution;
    if (!res) return null;
    return {
      x: (wx - ox) / res,
      y: mapData.height - (wy - oy) / res,
    };
  };

  const getWaypointRingColor = (name: string): string => {
    if (status?.current_target === name) return "#C2593F"; // Terracotta active target
    const tblStatus = status?.table_statuses?.[name];
    if (tblStatus === "delivered") return "#3F6E58"; // Sage
    if (tblStatus === "waiting_confirmation") return "#B0893E"; // Gold
    if (tblStatus === "timed_out" || tblStatus === "cancelled") return "#B4322E"; // Crimson
    if (name === "home") return "#3F6E58";
    if (name === "kitchen") return "#B0893E";
    return "#5C5149";
  };

  const pathPointsStr =
    mapData && path.length > 1
      ? path
          .map((pt) => toPixel(pt.x, pt.y))
          .filter((p): p is { x: number; y: number } => p !== null)
          .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
          .join(" ")
      : "";

  const robotPixel = pose ? toPixel(pose.x, pose.y) : null;

  return (
    <section className="card">
      <div className="card-header">
        <div className="card-title-group">
          <MapPin size={17} color="#C2593F" />
          <h2 className="card-title">Live Restaurant Floor Map</h2>
          <span className="card-tag">Passive View</span>
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          <span className={`pill ${pose ? "pill-sage" : "pill-muted"}`}>
            <Compass size={12} />
            {pose
              ? `Pose: (${pose.x.toFixed(2)}, ${pose.y.toFixed(2)}, ${(
                  (pose.yaw * 180) /
                  Math.PI
                ).toFixed(0)}°)`
              : "Live Pose: Unavailable (/amcl_pose)"}
          </span>
          <span className={`pill ${path.length > 0 ? "pill-terracotta" : "pill-muted"}`}>
            {path.length > 0 ? `Nav2 Path: ${path.length} pts` : "Global Path: Idle / Not exposed"}
          </span>
        </div>
      </div>

      {!mapData ? (
        <div className="alert alert-gold">
          <span>Occupancy map unavailable — waiting for /api/map or /map topic.</span>
        </div>
      ) : (
        <div className="map-canvas-frame">
          <div
            style={{
              position: "relative",
              width: "100%",
              aspectRatio: `${mapData.width} / ${mapData.height}`,
            }}
          >
            <canvas
              ref={canvasRef}
              style={{
                width: "100%",
                height: "100%",
                display: "block",
                borderRadius: 6,
                imageRendering: "pixelated",
                border: "1px solid #D2C7B8",
              }}
            />
            <svg
              viewBox={`0 0 ${mapData.width} ${mapData.height}`}
              style={{
                position: "absolute",
                inset: 0,
                width: "100%",
                height: "100%",
                pointerEvents: "none",
              }}
            >
              {/* Nav2 Global Path Overlay */}
              {pathPointsStr && (
                <polyline
                  fill="none"
                  stroke="#C2593F"
                  strokeWidth={1.8}
                  strokeDasharray="3.5 2.5"
                  strokeLinecap="round"
                  points={pathPointsStr}
                />
              )}

              {/* Named Locations (Home, Kitchen, Tables 1-3) */}
              {config &&
                Object.entries(config.locations).map(([name, wp]) => {
                  const pt = toPixel(wp.x, wp.y);
                  if (!pt) return null;
                  const ring = getWaypointRingColor(name);
                  const isTarget = status?.current_target === name;
                  return (
                    <g key={name} transform={`translate(${pt.x}, ${pt.y})`}>
                      {isTarget && (
                        <circle
                          r={8.5}
                          fill="rgba(194, 89, 63, 0.16)"
                          stroke="#C2593F"
                          strokeWidth={1}
                        />
                      )}
                      <circle
                        r={4.2}
                        fill="#FFFFFF"
                        stroke={ring}
                        strokeWidth={1.8}
                      />
                      <text
                        x={0}
                        y={-7}
                        textAnchor="middle"
                        fill="#1F1916"
                        fontSize={6.2}
                        fontWeight={700}
                        fontFamily="JetBrains Mono, monospace"
                      >
                        {WAYPOINT_LABELS[name] ?? name}
                      </text>
                    </g>
                  );
                })}

              {/* Live AMCL Robot Pose Marker */}
              {robotPixel && pose && (
                <g
                  transform={`translate(${robotPixel.x}, ${robotPixel.y}) rotate(${
                    (-pose.yaw * 180) / Math.PI
                  })`}
                >
                  <circle
                    r={6.2}
                    fill="rgba(63, 110, 88, 0.22)"
                    stroke="#3F6E58"
                    strokeWidth={1.2}
                  />
                  <polygon
                    points="6,0 -4,-3.6 -2.2,0 -4,3.6"
                    fill="#C2593F"
                    stroke="#FFFFFF"
                    strokeWidth={0.8}
                  />
                </g>
              )}
            </svg>
          </div>

          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              flexWrap: "wrap",
              gap: 10,
              marginTop: 10,
              fontSize: 11.5,
              color: "#5C5149",
            }}
          >
            <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
              <span>
                <span className="dot" style={{ color: "#3F6E58", marginRight: 5 }} />
                Home / Delivered
              </span>
              <span>
                <span className="dot" style={{ color: "#C2593F", marginRight: 5 }} />
                Active Target / Global Path
              </span>
              <span>
                <span className="dot" style={{ color: "#B0893E", marginRight: 5 }} />
                Kitchen / Awaiting Confirm
              </span>
              <span>
                <span className="dot" style={{ color: "#B4322E", marginRight: 5 }} />
                Timed Out / Cancelled
              </span>
            </div>
            <span className="mono">
              {mapData.width}×{mapData.height}px · {mapData.resolution}m/px · source:{" "}
              {mapData.source}
            </span>
          </div>
        </div>
      )}
    </section>
  );
}
