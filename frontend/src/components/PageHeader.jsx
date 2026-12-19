export default function PageHeader({ title, subtitle, actions, className = "" }) {
  return (
    <div className={`page-header ${className}`.trim()}>
      <div>
        <h2 className="page-header-title">{title}</h2>
        {subtitle && <p className="page-header-subtitle">{subtitle}</p>}
      </div>
      {actions && <div className="page-header-actions">{actions}</div>}
    </div>
  );
}
