import { useState } from "react";

function looksBrokenText(value) {
  const text = String(value || "").trim();
  if (!text) return true;
  return /[?]{2,}|Ã|å|æ|ç|é|褰|鍓|璇|锛|銆/.test(text);
}

function normalizeSuggestionLabel(value, index) {
  const text = String(value || "").trim();
  if (looksBrokenText(text)) return `行动选项 ${index + 1}`;
  return text;
}

export default function ActionPanel({ disabled, onSubmit, suggestions = [], allowCustomInput = true }) {
  const [text, setText] = useState("");

  const handleSubmit = (event) => {
    event.preventDefault();
    const value = text.trim();
    if (!value || disabled) return;
    onSubmit(value);
    setText("");
  };

  const handleSuggestion = (item) => {
    if (disabled) return;
    if (allowCustomInput) {
      setText(item);
      return;
    }
    onSubmit(item);
  };

  return (
    <form className="action-panel" onSubmit={handleSubmit}>
      {suggestions.length ? (
        <div className="suggestion-list">
          {suggestions.map((item, index) => (
            <button
              key={`${index}-${item}`}
              type="button"
              className="suggestion-button"
              disabled={disabled}
              onClick={() => handleSuggestion(item)}
              title={String(item || "")}
            >
              {normalizeSuggestionLabel(item, index)}
            </button>
          ))}
        </div>
      ) : null}

      {allowCustomInput ? (
        <>
          <label className="form-row">
            <span>{"本轮行动"}</span>
            <textarea
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder={"输入你准备执行的行动，例如试探、潜入、保护、交涉或直接出手。"}
              rows={5}
              disabled={disabled}
            />
          </label>
          <button type="submit" className="primary-button" disabled={disabled}>
            {"执行行动"}
          </button>
        </>
      ) : (
        <p className="mode-hint">{"固定模式下不能自由输入，请从上方给定的推荐行动中选择一项。"}</p>
      )}
    </form>
  );
}
