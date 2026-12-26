import { useState } from "react";
import type { ElicitationAction, ElicitationRequest } from "../types";

interface Props {
  request: ElicitationRequest;
  /** Only the latest message can still be answered. */
  actionable: boolean;
  onAnswer?: (action: ElicitationAction) => void;
}

const TOOL_LABELS: Record<string, string> = {
  delete_event: "일정 삭제",
  respond_to_event: "일정 응답",
};

/** Approve / cancel card for an action an MCP server asked the user to confirm. */
export function ElicitationCard({ request, actionable, onAnswer }: Props) {
  const [answered, setAnswered] = useState<ElicitationAction | null>(null);
  const label = TOOL_LABELS[request.tool_name] ?? request.tool_name;
  const message = request.requests
    .map((r) => r.message)
    .filter(Boolean)
    .join("\n");
  const canAct = actionable && !answered && !!onAnswer;

  const answer = (action: ElicitationAction) => {
    if (!canAct) return;
    setAnswered(action);
    onAnswer?.(action);
  };

  return (
    <div className="elicitation-card" role="group" aria-label={`${label} 확인`}>
      <div className="elicitation-card-title">확인이 필요합니다 · {label}</div>
      {message && <div className="elicitation-card-message">{message}</div>}
      {canAct ? (
        <div className="elicitation-card-actions">
          <button
            type="button"
            className="elicitation-btn elicitation-btn-danger"
            onClick={() => answer("accept")}
          >
            승인
          </button>
          <button
            type="button"
            className="elicitation-btn"
            onClick={() => answer("decline")}
          >
            취소
          </button>
        </div>
      ) : (
        <div className="elicitation-card-status">
          {answered === "accept"
            ? "승인했습니다."
            : answered
              ? "취소했습니다."
              : "응답이 끝난 요청입니다."}
        </div>
      )}
    </div>
  );
}
