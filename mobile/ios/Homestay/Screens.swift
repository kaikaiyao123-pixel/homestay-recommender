import SwiftUI

/// 登录/注册：成功后 JWT 存 Keychain，失败显示服务端 detail。
struct AuthScreen: View {
    var onDone: () -> Void
    @State private var name = ""
    @State private var pwd = ""
    @State private var mode = "login"
    @State private var error = ""
    @State private var busy = false

    var body: some View {
        VStack(spacing: 14) {
            Text("民宿房源智能推荐").font(.title2).bold()
            Picker("", selection: $mode) {
                Text("登录").tag("login")
                Text("注册").tag("register")
            }.pickerStyle(.segmented)
            TextField("用户名", text: $name).textFieldStyle(.roundedBorder)
                .autocapitalization(.none).disableAutocorrection(true)
            SecureField("密码", text: $pwd).textFieldStyle(.roundedBorder)
            if !error.isEmpty { Text(error).foregroundColor(.red).font(.footnote) }
            Button(action: submit) {
                if busy { ProgressView() } else { Text(mode == "login" ? "登录" : "注册") }
            }.buttonStyle(.borderedProminent).disabled(busy)
        }.padding(20)
    }

    private func submit() {
        busy = true; error = ""
        Task {
            do {
                let path = mode == "login" ? Api.Path.LOGIN : Api.Path.REGISTER
                let data = try await Api.post(path, ["username": name, "password": pwd])
                let token = JSONValue.string((data as? [String: Any])?["access_token"])
                _ = TokenStore.set(token)
                await MainActor.run { onDone() }
            } catch {
                await MainActor.run { self.error = Api.errorMessage(error) }
            }
            await MainActor.run { busy = false }
        }
    }
}

/// 推荐：调 /api/recommend，展示标题/价格/理由，点卡片进详情 WebView。
struct RecommendScreen: View {
    var onOpen: (String) -> Void
    @State private var items: [[String: Any]] = []
    @State private var error = ""

    var body: some View {
        VStack(alignment: .leading) {
            Text("为你推荐").font(.title3).bold()
            if !error.isEmpty { Text(error).foregroundColor(.red).font(.footnote) }
            List(items, id: \.self) { rec in
                let l = JSONValue.object(rec["listing"]) ?? rec
                let title = JSONValue.string(l["title"])
                let price = JSONValue.string(l["price_per_night"])
                let reason = JSONValue.string(rec["reason"])
                Button {
                    onOpen(JSONValue.string(l["id"]))
                } label: {
                    VStack(alignment: .leading) {
                        Text(title).font(.headline)
                        Text("¥\(price)/晚 · \(reason)").font(.caption).foregroundColor(.secondary)
                    }
                }
            }.listStyle(.plain)
        }.padding(.horizontal, 8)
        .task { await load() }
    }

    private func load() async {
        do {
            let prefs: [String: Any] = [
                "destination": "", "max_price": 2000, "tags": [String](),
            ]
            let body: [String: Any] = ["preference": prefs, "limit": 20, "client_id": "native"]
            let data = try await Api.post(Api.Path.RECOMMEND, body)
            items = JSONValue.array(data) ?? []
        } catch { error = Api.errorMessage(error) }
    }
}

/// 订单：状态徽章 + 代办动作（与 Web 同一状态机），详情深链可跳收银台。
struct OrdersScreen: View {
    var onPay: (String) -> Void
    @State private var items: [[String: Any]] = []
    @State private var error = ""

    var body: some View {
        VStack(alignment: .leading) {
            Text("我的订单").font(.title3).bold()
            if !error.isEmpty { Text(error).foregroundColor(.red).font(.footnote) }
            List(items, id: \.self) { o in
                let status = JSONValue.string(o["status"])
                let no = JSONValue.string(o["payment_no"])
                let title = JSONValue.string(o["title"])
                VStack(alignment: .leading, spacing: 6) {
                    Text("\(title) · \(status)").font(.headline)
                    HStack {
                        if JSONValue.bool(o["can_check_in"]) {
                            Button("办理入住") { Task { await act(o, "check-in") } }
                        }
                        if JSONValue.bool(o["can_check_out"]) {
                            Button("办理退房") { Task { await act(o, "check-out") } }
                        }
                        if !no.isEmpty {
                            Button("去支付") { onPay(no) }
                        }
                    }.buttonStyle(.bordered)
                }
            }.listStyle(.plain)
        }.padding(.horizontal, 8)
        .task { await load() }
    }

    private func load() async {
        do { items = JSONValue.array(try await Api.get(Api.Path.ORDERS)) ?? [] }
        catch { error = Api.errorMessage(error) }
    }

    private func act(_ order: [String: Any], _ action: String) async {
        let id = JSONValue.string(order["id"])
        do {
            _ = try await Api.post("\(Api.Path.ORDERS)/\(id)/\(action)")
            await load()
        } catch { await MainActor.run { error = Api.errorMessage(error) } }
    }
}

/// 即时通讯：原生 WS 帧驱动，消息一律 Text 渲染。
struct ImScreen: View {
    @StateObject private var ws = WsClient()
    @State private var conv = ""
    @State private var text = ""

    var body: some View {
        VStack {
            Text("人工客服").font(.title3).bold()
            ScrollView {
                ForEach(ws.messages) { line in
                    Text("[\(line.who)] \(line.body)")
                        .frame(maxWidth: .infinity, alignment: .leading).padding(4)
                }
            }
            HStack {
                TextField("输入消息", text: $text).textFieldStyle(.roundedBorder)
                Button("发送") { send() }.buttonStyle(.borderedProminent)
            }
        }.padding(16).onAppear(perform: bootstrap)
    }

    private func bootstrap() {
        Task { @MainActor in
            do {
                let data = try await Api.post(Api.Path.IM_TICKET)
                let c = JSONValue.object((data as? [String: Any])?["conversation"])
                let id = JSONValue.string(c?["id"])
                conv = id
                await ws.connect()
                if !id.isEmpty { ws.subscribe(conv: id) }
            } catch { /* 离线：允许下次重试 */ }
        }
    }

    private func send() {
        guard !text.trimmingCharacters(in: .whitespaces).isEmpty, !conv.isEmpty else { return }
        ws.sendSend(conv: conv, text: text)
        ws.appendLocal(who: "user", body: text)   // 乐观气泡；服务端 message 帧另算，靠 client_msg_id 语义天然对齐
        text = ""
    }
}

/// 运营后台：调用现有 /api/admin/*，按角色隐藏写操作（viewer 只读）。
/// 多视图：概览 / 房源 / 订单 / 支付财务 / 用户权限 / 内容客服 / 设置审计 / 即时通讯。
struct OperationsScreen: View {
    @State private var role = "user"
    @State private var overview: [String: Any]? = nil
    @State private var error = ""
    @State private var section = "概览"

    private let sections = ["概览", "房源", "订单", "支付财务", "用户权限", "内容客服", "设置审计", "即时通讯"]
    private var canWrite: Bool { role == "admin" || role == "operator" }

    var body: some View {
        VStack(alignment: .leading) {
            Text("运营后台").font(.title3).bold()
            Text("当前角色：\(role)").font(.caption).foregroundColor(.secondary)
            if !error.isEmpty { Text(error).foregroundColor(.red).font(.footnote) }
            Picker("视图", selection: $section) {
                ForEach(sections, id: \.self) { Text($0).tag($0) }
            }.pickerStyle(.menu)
            ScrollView {
                sectionBody
            }
        }.padding(16).task { await load() }
    }

    @ViewBuilder
    private var sectionBody: some View {
        switch section {
        case "概览":
            if let ov = overview {
                ForEach([("用户", "users"), ("房源", "online_listings"), ("订单", "orders"), ("营收", "revenue")], id: \.0) { pair in
                    Text("\(pair.0): \(JSONValue.string(ov[pair.1]))").padding(4)
                }
            }
        case "房源":
            AdminListView(path: Api.Path.ADMIN_PREFIX + "listings", title: "房源管理", canWrite: canWrite)
        case "订单":
            AdminListView(path: Api.Path.ADMIN_PREFIX + "orders", title: "订单管理", canWrite: canWrite)
        case "支付财务":
            AdminListView(path: Api.Path.ADMIN_PREFIX + "payments", title: "支付流水", canWrite: false)
        case "用户权限":
            AdminListView(path: Api.Path.ADMIN_PREFIX + "users", title: "用户与角色", canWrite: role == "admin")
        case "内容客服":
            AdminListView(path: Api.Path.ADMIN_PREFIX + "feedback", title: "反馈与会话", canWrite: canWrite)
        case "设置审计":
            AdminListView(path: Api.Path.ADMIN_PREFIX + "audit-log", title: "设置与审计", canWrite: false)
        case "即时通讯":
            AdminListView(path: Api.Path.ADMIN_PREFIX + "im/conversations", title: "IM 工作台", canWrite: canWrite)
        default:
            EmptyView()
        }
    }

    private func load() async {
        do {
            let me = try await Api.get(Api.Path.ME)
            role = JSONValue.string((me as? [String: Any])?["role"])
            overview = JSONValue.object(try await Api.get(Api.Path.ADMIN_PREFIX + "overview"))
        } catch { await MainActor.run { error = Api.errorMessage(error) } }
    }
}

/// 后台通用列表视图：拉取 /api/admin/* 并以 Text 呈现原始字段，避免重复造轮子。
private struct AdminListView: View {
    let path: String
    let title: String
    let canWrite: Bool
    @State private var rows: [[String: Any]] = []
    @State private var error = ""

    var body: some View {
        VStack(alignment: .leading) {
            Text(title).font(.headline)
            if !error.isEmpty { Text(error).foregroundColor(.red).font(.footnote) }
            ForEach(rows.indices, id: \.self) { i in
                VStack(alignment: .leading) {
                    ForEach(Array(rows[i].keys.sorted().prefix(4)), id: \.self) { key in
                        Text("\(key): \(JSONValue.string(rows[i][key]))").font(.caption)
                    }
                }.padding(6).background(Color.gray.opacity(0.08)).cornerRadius(6)
            }
        }.task {
            do {
                let data = try await Api.get(path)
                if let arr = JSONValue.array(data) { rows = arr }
                else if let obj = JSONValue.object(data) { rows = [obj] }
            } catch { error = Api.errorMessage(error) }
        }
    }
}
