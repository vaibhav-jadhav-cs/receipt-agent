export default function Card({
  title,
  subtitle,
  actions,
  compact = false,
  className = "",
  style,
  children,
}) {
  return (
    <section
      className={`card ${compact ? "card-compact" : ""} ${className}`.trim()}
      style={style}
    >
      {(title || subtitle || actions) && (
        <div className="section-header" style={{ marginBottom: "0.75rem" }}>
          <div>
            {title && <h3 style={{ margin: 0 }}>{title}</h3>}
            {subtitle && (
              <p className="muted" style={{ margin: "0.2rem 0 0" }}>
                {subtitle}
              </p>
            )}
          </div>
          {actions && <div className="page-header-actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}
