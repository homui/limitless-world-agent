export default function LogPanel({ logs }) {
  return (
    <div className="panel log-panel">
      <h3>剧情记录</h3>
      {logs.length === 0 ? <p>等待开始...</p> : null}
      {logs.map((item, idx) => (
        <pre key={idx} className="log-item">{item}</pre>
      ))}
    </div>
  );
}
