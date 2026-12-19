import { useId, useMemo, useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

const DONUT_COLORS = [
  "var(--chart-1)",
  "var(--chart-2)",
  "var(--chart-3)",
  "var(--chart-4)",
  "var(--chart-5)",
  "var(--chart-6)",
];

function CustomChartTooltip({ active, payload, label, currency, valueLabel }) {
  if (!active || !payload || payload.length === 0) return null;
  const entry = payload[0];
  const itemLabel = label || entry?.payload?._label || entry?.name || "";
  const val = Number(entry?.value ?? 0);
  return (
    <div className="ra-chart-tooltip">
      <div className="ra-chart-tooltip-label">{itemLabel}</div>
      <div className="ra-chart-tooltip-value">
        {valueLabel}: <strong>{currency} {val.toFixed(2)}</strong>
      </div>
    </div>
  );
}

export default function AccessibleChart({
  title,
  type = "bar",
  data = [],
  labelKey = "label",
  valueKey = "value",
  currency = "INR",
  valueLabel = "Amount",
  onItemClick,
}) {
  const [viewAsTable, setViewAsTable] = useState(false);
  const gradId = useId();

  const chartRows = useMemo(
    () =>
      (data || []).map((row) => ({
        ...row,
        _label: String(row[labelKey] ?? ""),
        _numericValue: Number(row[valueKey] ?? 0),
        _rawValue: String(row[valueKey] ?? "0"),
      })),
    [data, labelKey, valueKey]
  );

  const totalValue = useMemo(
    () => chartRows.reduce((sum, r) => sum + (Number.isFinite(r._numericValue) ? r._numericValue : 0), 0),
    [chartRows]
  );

  function handleBarClick(entry) {
    if (typeof onItemClick === "function" && entry) {
      onItemClick(entry._label, entry);
    }
  }

  return (
    <div className="chart-card">
      <div className="chart-card-header">
        <h3 style={{ margin: 0, fontSize: "1rem" }}>{title}</h3>
        {chartRows.length > 0 && (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            aria-pressed={viewAsTable}
            onClick={() => setViewAsTable((v) => !v)}
          >
            {viewAsTable ? "View as chart" : "View as table"}
          </button>
        )}
      </div>

      {chartRows.length === 0 ? (
        <p className="muted" style={{ margin: "1rem 0" }}>
          No data for this period.
        </p>
      ) : viewAsTable ? (
        <div className="table-wrap" style={{ marginTop: "0.75rem" }}>
          <table className="receipts-table" aria-label={`${title} data table`}>
            <thead>
              <tr>
                <th>Item</th>
                <th className="num">
                  {valueLabel} ({currency})
                </th>
                {typeof onItemClick === "function" && <th>Action</th>}
              </tr>
            </thead>
            <tbody>
              {chartRows.map((row, idx) => (
                <tr key={`${row._label}-${idx}`}>
                  <td>{row._label}</td>
                  <td className="num">
                    {currency} {row._rawValue}
                  </td>
                  {typeof onItemClick === "function" && (
                    <td>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => handleBarClick(row)}
                      >
                        Filter
                      </button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : type === "donut" ? (
        <div
          className="donut-layout"
          role="img"
          aria-label={`${title} donut chart (${chartRows.length} entries)`}
        >
          <div className="donut-canvas">
            <ResponsiveContainer width="100%" height={220}>
              <PieChart>
                <Pie
                  data={chartRows}
                  dataKey="_numericValue"
                  nameKey="_label"
                  innerRadius="62%"
                  outerRadius="88%"
                  paddingAngle={2}
                  onClick={(_, idx) => handleBarClick(chartRows[idx])}
                  style={typeof onItemClick === "function" ? { cursor: "pointer" } : undefined}
                >
                  {chartRows.map((row, idx) => (
                    <Cell
                      key={`${row._label}-${idx}`}
                      fill={DONUT_COLORS[idx % DONUT_COLORS.length]}
                      stroke="var(--surface)"
                      strokeWidth={2}
                    />
                  ))}
                </Pie>
                <Tooltip content={<CustomChartTooltip currency={currency} valueLabel={valueLabel} />} />
              </PieChart>
            </ResponsiveContainer>
            <div className="donut-center" aria-hidden="true">
              <span className="donut-center-label">Total</span>
              <span className="donut-center-value">
                {currency} {totalValue.toFixed(0)}
              </span>
            </div>
          </div>
          <ul className="donut-legend">
            {chartRows.slice(0, 6).map((row, idx) => (
              <li key={`${row._label}-${idx}`} className="donut-legend-item">
                <button
                  type="button"
                  className="donut-legend-btn"
                  onClick={() => handleBarClick(row)}
                  disabled={typeof onItemClick !== "function"}
                >
                  <span
                    className="donut-legend-dot"
                    style={{ backgroundColor: DONUT_COLORS[idx % DONUT_COLORS.length] }}
                  />
                  <span className="donut-legend-name">{row._label}</span>
                  <span className="donut-legend-val money">
                    {currency} {row._rawValue}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div
          className="chart-container"
          role="img"
          aria-label={`${title} ${type} chart (${chartRows.length} entries)`}
        >
          <ResponsiveContainer width="100%" height={260}>
            {type === "area" || type === "line" ? (
              <AreaChart data={chartRows} margin={{ top: 10, right: 16, left: 8, bottom: 20 }}>
                <defs>
                  <linearGradient id={`${gradId}-area`} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#4F46E5" stopOpacity={0.32} />
                    <stop offset="100%" stopColor="#7C3AED" stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" vertical={false} />
                <XAxis dataKey="_label" tick={{ fontSize: 12, fill: "var(--muted)" }} axisLine={false} tickLine={false} />
                <YAxis tick={{ fontSize: 12, fill: "var(--muted)" }} axisLine={false} tickLine={false} />
                <Tooltip content={<CustomChartTooltip currency={currency} valueLabel={valueLabel} />} />
                <Area
                  type="monotone"
                  dataKey="_numericValue"
                  stroke="var(--chart-1)"
                  strokeWidth={2.5}
                  fill={`url(#${gradId}-area)`}
                  dot={{ r: 3.5, fill: "var(--chart-1)", strokeWidth: 0 }}
                  activeDot={{ r: 5 }}
                />
              </AreaChart>
            ) : (
              <BarChart data={chartRows} margin={{ top: 10, right: 16, left: 8, bottom: 32 }}>
                <defs>
                  <linearGradient id={`${gradId}-bar`} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#4F46E5" />
                    <stop offset="100%" stopColor="#7C3AED" />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" vertical={false} />
                <XAxis
                  dataKey="_label"
                  tick={{ fontSize: 11, fill: "var(--muted)" }}
                  interval={0}
                  angle={-20}
                  textAnchor="end"
                  height={50}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis tick={{ fontSize: 12, fill: "var(--muted)" }} axisLine={false} tickLine={false} />
                <Tooltip content={<CustomChartTooltip currency={currency} valueLabel={valueLabel} />} />
                <Bar
                  dataKey="_numericValue"
                  fill={`url(#${gradId}-bar)`}
                  radius={[6, 6, 0, 0]}
                  onClick={(_, index) => handleBarClick(chartRows[index])}
                  style={typeof onItemClick === "function" ? { cursor: "pointer" } : undefined}
                />
              </BarChart>
            )}
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
