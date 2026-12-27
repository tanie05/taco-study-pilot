import { useCallback, useEffect, useRef, useState } from "react";
import {
  getConversationMessages,
  listConversations,
  sendChatMessage,
  subscribeToChatEvents,
} from "../services/api";

const FAILED_TEXT = "Something went wrong.";

// Maps stored messages to what the window renders. A failed assistant
// message shows its error text; one still being answered is returned
// separately so the caller can follow it over SSE.
function toDisplay(rows) {
  const messages = [];
  let pending = null;
  for (const row of rows) {
    if (row.role === "user") {
      messages.push({ role: "user", text: row.content });
    } else if (row.status === "ready") {
      messages.push({ role: "assistant", text: row.content, sources: row.sources });
    } else if (row.status === "failed") {
      messages.push({ role: "assistant", text: row.error || FAILED_TEXT });
    } else {
      pending = row.id;
    }
  }
  return { messages, pending };
}

export default function ChatWindow({ workspaceId }) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [loadingHistory, setLoadingHistory] = useState(true);
  const [conversationId, setConversationId] = useState(null);

  const [status, setStatus] = useState("Thinking...");
  const unsubscribeRef = useRef(null);
  const bottomRef = useRef(null);

  // Close any open stream if the window unmounts mid-answer.
  useEffect(() => () => unsubscribeRef.current?.(), []);

  // Keep the newest message in view (history load, new turns, status changes).
  useEffect(() => {
    bottomRef.current?.scrollIntoView?.({ block: "end" });
  }, [messages, sending, loadingHistory]);

  const finish = useCallback((text, sources) => {
    unsubscribeRef.current?.();
    unsubscribeRef.current = null;
    setMessages((prev) => [...prev, { role: "assistant", text, sources }]);
    setSending(false);
  }, []);

  const follow = useCallback(
    (messageId) => {
      setSending(true);
      setStatus("Thinking...");
      unsubscribeRef.current?.();
      unsubscribeRef.current = subscribeToChatEvents(messageId, {
        onEvent: ({ stage, message, error, answer, sources }) => {
          if (stage === "ready") return finish(answer, sources);
          if (stage === "failed") return finish(error || FAILED_TEXT);
          if (message) setStatus(message);
        },
        // EventSource auto-reconnects; the server replays current state.
        onError: () => setStatus("Having trouble connecting, retrying..."),
      });
    },
    [finish]
  );

  // Restore the most recent conversation of this workspace after a reload.
  useEffect(() => {
    let cancelled = false;
    setLoadingHistory(true);
    (async () => {
      try {
        const [latest] = await listConversations(workspaceId);
        if (cancelled) return;
        if (!latest) return;
        const rows = await getConversationMessages(latest.id);
        if (cancelled) return;
        const { messages: restored, pending } = toDisplay(rows);
        setConversationId(latest.id);
        setMessages(restored);
        if (pending) follow(pending);
      } catch {
        // History is a convenience; start with an empty chat if it can't load.
      } finally {
        if (!cancelled) setLoadingHistory(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [workspaceId, follow]);

  function handleNewChat() {
    if (sending) return;
    setConversationId(null);
    setMessages([]);
  }

  async function handleSend() {
    const question = input.trim();
    if (!question || sending || loadingHistory) return;

    setMessages((prev) => [...prev, { role: "user", text: question }]);
    setInput("");
    setSending(true);
    setStatus("Thinking...");

    try {
      const { message_id, conversation_id } = await sendChatMessage(workspaceId, question, conversationId);
      setConversationId(conversation_id);
      follow(message_id);
    } catch (err) {
      finish(err.response?.data?.error || FAILED_TEXT);
    }
  }

  return (
    <div className="chat-window">
      <div className="chat-messages">
        {loadingHistory && <div className="chat-message chat-message-assistant">Loading conversation...</div>}
        {messages.map((m, i) => (
          <div key={i} className={`chat-message chat-message-${m.role}`}>
            {m.text}
          </div>
        ))}
        {sending && <div className="chat-message chat-message-assistant">{status}</div>}
        <div ref={bottomRef} />
      </div>
      <div className="chat-input">
        <button onClick={handleNewChat} disabled={sending || loadingHistory || messages.length === 0}>
          New chat
        </button>
        <input
          value={input}
          placeholder="Ask a question about your documents..."
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && handleSend()}
          disabled={loadingHistory}
        />
        <button onClick={handleSend} disabled={sending || loadingHistory}>
          Send
        </button>
      </div>
    </div>
  );
}
