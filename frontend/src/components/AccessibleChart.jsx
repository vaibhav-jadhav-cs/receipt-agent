import { useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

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
      ) : (
        <div
          className="chart-container"
          role="img"
          aria-label={`${title} ${type} chart (${chartRows.length} entries)`}
        >
          <ResponsiveContainer width="100%" height={260}>
            {type === "line" ? (
              <LineChart data={chartRows} margin={{ top: 10, right: 16, left: 8, bottom: 20 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="_label" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 12 }} />
                <Tooltip formatter={(val) => [`${currency} ${Number(val).toFixed(2)}`, valueLabel]} />
                <Line
                  type="monotone"
                  dataKey="_numericValue"
                  stroke="var(--chart-1)"
                  strokeWidth={2.5}
                  dot={{ r: 4 }}
                />
              </LineChart>
            ) : (
              <BarChart data={chartRows} margin={{ top: 10, right: 16, left: 8, bottom: 32 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis
                  dataKey="_label"
                  tick={{ fontSize: 11 }}
                  interval={0}
                  angle={-15}
                  textAnchor="end"
                />
                <YAxis tick={{ fontSize: 12 }} />
                <Tooltip formatter={(val) => [`${currency} ${Number(val).toFixed(2)}`, valueLabel]} />
                <Bar
                  dataKey="_numericValue"
                  fill="var(--chart-1)"
                  radius={[6, 6, 0, 0]}
                  cursor={typeof onItemClick === "function" ? "pointer" : "default"}
                  onClick={(barData) => handleBarClick(barData?.payload || barData)}
                />
              </BarChart>
            )}
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
