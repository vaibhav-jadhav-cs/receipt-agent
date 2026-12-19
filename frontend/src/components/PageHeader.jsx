import Icon from "./Icon";

export default function PageHeader({ title, subtitle, icon, actions, className = "" }) {
  return (
    <div className={`page-header ${className}`.trim()}>
      <div className="page-header-main">
        {icon && (
          <span className="page-header-icon" aria-hidden="true">
            <Icon name={icon} size={20} />
          </span>
        )}
        <div>
          <h2 className="page-header-title">{title}</h2>
          {subtitle && <p className="page-header-subtitle">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="page-header-actions">{actions}</div>}
    </div>
  );
}
