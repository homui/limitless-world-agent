function StatBar({ label, value }) {
  const safeValue = Math.max(0, Math.min(100, Number(value || 0)));
  return (
    <div className="stat-row">
      <div className="stat-label-line">
        <span>{label}</span>
        <span>{safeValue}%</span>
      </div>
      <div className="stat-track">
        <div className="stat-fill" style={{ width: `${safeValue}%` }} />
      </div>
    </div>
  );
}

export default function SessionMeta({ session }) {
  if (!session) return null;

  return (
    <section className="panel-block">
      <div className="panel-label">角色状态</div>
      <dl className="status-list">
        <div>
          <dt>姓名</dt>
          <dd>{session.player.name}</dd>
        </div>
        <div>
          <dt>身份</dt>
          <dd>{session.player.identity}</dd>
        </div>
        <div>
          <dt>当前状态</dt>
          <dd>{session.player.status_summary || "暂无额外状态说明"}</dd>
        </div>
        <div>
          <dt>境界 / 序列</dt>
          <dd>{session.player.level || "待确认"}</dd>
        </div>
        <div>
          <dt>武器</dt>
          <dd>{session.player.weapons?.join(" / ") || "暂无"}</dd>
        </div>
        <div>
          <dt>法宝 / 资源</dt>
          <dd>{session.player.artifacts?.join(" / ") || "暂无"}</dd>
        </div>
      </dl>
      <div className="stat-stack">
        <StatBar label="主线推进" value={session.quests.main_progress} />
        <StatBar label="隐藏推进" value={session.quests.hidden_progress} />
      </div>
      <div className="run-status">{session.ended ? `本局已结束 / ${session.outcome || "unknown"}` : "进行中"}</div>
    </section>
  );
}
