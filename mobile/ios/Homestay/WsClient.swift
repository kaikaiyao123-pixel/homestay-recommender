import Foundation

/// 原生 WebSocket（URLSessionWebSocketTask）：一次性票据握手、帧协议与断线重连。
/// 帧语义来自 mobile/contract/im_frames.json，与 Android 端 WsClient.kt 对齐。
/// 一行聊天消息（已归一化为纯文本，永远不做 HTML 渲染）。
struct ImLine: Identifiable {
    let id = UUID()
    let who: String
    let body: String
}

@MainActor
final class WsClient: ObservableObject {
    /// (type, rawText) 事件回调（扩展预留）；消息本体由 @Published messages 驱动 UI。
    var onFrame: (String, String) -> Void = { _, _ in }
    @Published private(set) var messages: [ImLine] = []

    private var task: URLSessionWebSocketTask?
    private var retry = 0
    private var closed = false
    private var reconnectWork: DispatchWorkItem?

    func connect() async {
        guard TokenStore.get() != nil else { return }   // 未登录不握手
        do {
            let ticketResp = try await Api.post(Api.Path.IM_TICKET)
            guard let obj = ticketResp as? [String: Any] else { return }
            let ticket = JSONValue.string(obj["ticket"])
            guard !ticket.isEmpty else { return }
            guard let url = URL(string: Config.wsBase + "/api/im/ws?ticket=\(ticket)") else { return }
            var req = URLRequest(url: url)
            req.setValue(Config.clientType, forHTTPHeaderField: "X-Client-Type")
            if let token = TokenStore.get() { req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
            task = URLSession.shared.webSocketTask(with: req)
            task?.resume()
            retry = 0
            receiveLoop()
        } catch {
            scheduleReconnect()
        }
    }

    private func receiveLoop() {
        task?.receive { [weak self] result in
            guard let self = self else { return }
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                switch result {
                case .success(let message):
                    if case .string(let text) = message { self.handle(text) }
                    self.receiveLoop()          // 继续下一帧
                case .failure:
                    self.scheduleReconnect()
                }
            }
        }
    }

    private func handle(_ text: String) {
        guard let obj = Api.decode(Data(text.utf8)) as? [String: Any] else { return }
        let type = JSONValue.string(obj["type"])
        onFrame(type, text)
        guard type == "message",
              let m = JSONValue.object(obj["message"]) else { return }
        // ACK 会先于 message 广播到达（见 im_frames 契约）；此处只渲染 message 帧，天然去重。
        messages.append(ImLine(
            who: JSONValue.string(m["sender_type"]),
            body: JSONValue.string(m["content"])
        ))
    }

    // MARK: 客户端帧
    func sendSend(conv: String, text: String) {
        send("send", ["conversation_id": conv, "client_msg_id": clientMsgId(), "content": text])
    }
    /// 本地乐观气泡（发送瞬间上屏）；服务端 message 帧独立渲染。
    func appendLocal(who: String, body: String) {
        messages.append(ImLine(who: who, body: body))
    }
    func sendTyping(conv: String) { send("typing", ["conversation_id": conv]) }
    func sendRead(conv: String, lastId: Int) {
        send("read", ["conversation_id": conv, "last_id": String(lastId)])
    }
    func subscribe(conv: String) { send("subscribe", ["conversation_id": conv]) }
    func ping() { send("ping", [:]) }

    private func send(_ type: String, _ pairs: [String: String]) {
        var body = pairs
        body["type"] = type
        guard let data = try? JSONSerialization.data(withJSONObject: body),
              let text = String(data: data, encoding: .utf8) else { return }
        task?.send(.string(text)) { _ in }
    }

    private func clientMsgId() -> String {
        let ms = Int(Date().timeIntervalSince1970 * 1000)
        let rand = UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(7)
        return "i-\(String(ms, radix: 36))-\(rand)"
    }

    private func scheduleReconnect() {
        guard !closed else { return }
        retry += 1
        let delay = min(30.0, pow(2.0, Double(min(retry, 5))))
        reconnectWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            Task { @MainActor in await self?.connect() }
        }
        reconnectWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    func close() {
        closed = true
        reconnectWork?.cancel()
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
    }
}
