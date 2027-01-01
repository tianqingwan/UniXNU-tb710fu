// SPDX-License-Identifier: BSD-2-Clause-Patent
// Foreground-only companion to the existing TB710FU telemetry cards.
import AppKit
import Darwin
import SwiftUI

struct OPDDailyStatus: Equatable, Sendable {
    enum PowerService: Sendable { case unknown, missing, partial, installed }
    enum Pogo: Sendable { case unknown, disabled, detached, attached, waiting, online }

    var mode: Int32?
    var service = PowerService.unknown
    var pogo = Pogo.unknown
    var pressure: Int32?
    var ramBytes: UInt64?
    var compressedBytes: UInt64?

    private static func number(_ key: String) -> Int32? {
        var value: Int32 = 0
        var size = MemoryLayout<Int32>.size
        guard sysctlbyname(key, &value, &size, nil, 0) == 0,
              size == MemoryLayout<Int32>.size else { return nil }
        return value
    }

    // A physical attachment or a pre-registered HID device alone cannot
    // distinguish a good link from a dock that missed its sync packet.
    static func link(enabled: Int32?, attached: Int32?, connected: Int32?) -> Pogo {
        if enabled == 0 { return .disabled }
        guard enabled == 1 else { return .unknown }
        if attached == 0 { return .detached }
        guard attached == 1 else { return .unknown }
        if connected == 1 { return .online }
        if connected == 0 { return .waiting }
        return .attached   // older driver lacks the handshake sysctl
    }

    static func read() -> OPDDailyStatus {
        var result = OPDDailyStatus()
        result.mode = number("kern.tb710fu_power_mode")
        result.pogo = link(enabled: number("kern.tb710fu_pogo"),
                           attached: number("kern.tb710fu_pogo_attached"),
                           connected: number("kern.tb710fu_pogo_connected"))
        let fs = FileManager.default
        let plist = fs.fileExists(atPath: "/Library/LaunchDaemons/com.tb710fu.power-mode.plist")
        let tool = fs.isExecutableFile(atPath: "/usr/local/bin/tb710fu-power-mode")
        result.service = plist && tool ? .installed : (plist || tool ? .partial : .missing)
        result.pressure = number("kern.memorystatus_vm_pressure_level")
        result.ramBytes = ProcessInfo.processInfo.physicalMemory

        // Compressor occupancy in physical pages. This is not the uncompressed
        // amount or a proxy for total memory use.
        let host = mach_host_self()
        defer { _ = mach_port_deallocate(mach_task_self_, host) }
        var vm = vm_statistics64_data_t()
        let words = MemoryLayout<vm_statistics64_data_t>.stride / MemoryLayout<integer_t>.stride
        var count = mach_msg_type_number_t(words)
        let rc = withUnsafeMutablePointer(to: &vm) { p in
            p.withMemoryRebound(to: integer_t.self, capacity: words) {
                host_statistics64(host, HOST_VM_INFO64, $0, &count)
            }
        }
        let pageSize = getpagesize()
        if rc == KERN_SUCCESS && Int(count) == words && pageSize > 0 {
            result.compressedBytes = UInt64(vm.compressor_page_count) * UInt64(pageSize)
        }
        return result
    }

    var modeName: String {
        switch mode {
        case 0: return "自动"
        case 1: return "低功耗"
        case 2: return "高性能"
        default: return "未读取"
        }
    }

    var serviceName: String {
        switch service {
        case .unknown: return "检查中"
        case .missing: return "未安装"
        case .partial: return "文件不齐"
        case .installed: return "已安装"
        }
    }

    var linkName: String {
        switch pogo {
        case .unknown: return "未知"
        case .disabled: return "已停用"
        case .detached: return "未吸附"
        case .attached: return "已吸附，通信未知"
        case .waiting: return "已吸附，待握手"
        case .online: return "通信正常"
        }
    }

    var pressureName: String {
        switch pressure {
        case 1: return "正常"
        case 2: return "偏高"
        case 4: return "紧张"
        default: return "未知"
        }
    }

    var memoryLine: String {
        let total = ramBytes.map { String(format: "%.2f GiB", Double($0) / 1_073_741_824) } ?? "—"
        let compressed = compressedBytes.map { String(format: "%.0f MiB", Double($0) / 1_048_576) } ?? "—"
        return "可见 \(total)  ·  压缩占用 \(compressed)"
    }
}

// Open the native per-power-source UI only on a deliberate user action.
@available(macOS 26.0, *)
struct OPDBatterySettingsLink: View {
    var body: some View {
        if let url = URL(string: "x-apple.systempreferences:com.apple.Battery-Settings.extension") {
            Link(destination: url) {
                Label("电池设置", systemImage: "arrow.up.right.square")
            }
            .help("打开系统设置，选择自动、低功耗或高性能")
        }
    }
}

@available(macOS 26.0, *)
struct OPDDailyPanel: View {
    let status: OPDDailyStatus
    @ObservedObject var kbd: OPDKeyboardController
    @Binding var selection: OPDControlCenterSection

    private var energyIcon: String {
        switch status.mode {
        case 1: return "leaf.fill"
        case 2: return "bolt.fill"
        default: return "slider.horizontal.3"
        }
    }

    private var keyboardTint: Color {
        switch status.pogo {
        case .online: return .green
        case .waiting: return .orange
        default: return .secondary
        }
    }

    var body: some View {
        VStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 10) {
                    Image(systemName: "ipad.landscape")
                        .font(.system(size: 23, weight: .medium))
                        .foregroundStyle(Color.mint)
                    Text("小新 Pro GT")
                        .font(.system(size: 20, weight: .semibold, design: .rounded))
                    Spacer(minLength: 4)
                    OPDBatterySettingsLink()
                        .buttonStyle(.bordered)
                        .controlSize(.large)
                        .tint(.white)
                }
                HStack(spacing: 10) {
                    Label("调频 · \(status.modeName)", systemImage: energyIcon)
                        .font(.headline)
                    Spacer(minLength: 4)
                    Text("同步服务\(status.serviceName)")
                        .font(.callout)
                        .foregroundStyle(status.service == .installed ? Color.white : Color.yellow)
                        .help("核查同步程序与启动配置是否齐全。左侧为内核实际报告的模式。")
                }
                if status.service == .missing || status.service == .partial {
                    Text("切换系统能源模式后，内核调频可能不会随之改变。")
                        .font(.caption).fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(16)
            .foregroundStyle(Color.white)
            .background(
                LinearGradient(colors: [Color(red: 0.07, green: 0.16, blue: 0.30),
                                        Color(red: 0.04, green: 0.32, blue: 0.37)],
                               startPoint: .topLeading, endPoint: .bottomTrailing),
                in: RoundedRectangle(cornerRadius: 18, style: .continuous))
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 284), spacing: 12)], spacing: 12) {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Label("磁吸键盘", systemImage: "keyboard")
                            .font(.headline)
                        Spacer(minLength: 4)
                        Text(status.linkName).foregroundStyle(keyboardTint)
                    }
                    HStack(spacing: 8) {
                        Button(kbd.isVisible ? "收起软键盘" : "呼出软键盘") {
                            kbd.toggle()
                        }
                        Button("键盘设置") { selection = .keyboard }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                }
                .dailyTile()
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Label("内存压力", systemImage: "memorychip")
                            .font(.headline)
                        Spacer(minLength: 4)
                        Text(status.pressureName)
                            .foregroundStyle(status.pressure == 4 ? Color.red :
                                             status.pressure == 2 ? Color.orange : Color.secondary)
                    }
                    Text(status.memoryLine)
                        .font(.callout.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .frame(minHeight: 32)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .dailyTile()
            }
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 8)], spacing: 8) {
                ForEach([OPDControlCenterSection.display, .touch, .pen, .power]) { section in
                    Button {
                        selection = section
                    } label: {
                        Label(section.title, systemImage: section.symbol)
                            .frame(maxWidth: .infinity, minHeight: 26)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                }
            }
        }
    }
}

private extension View {
    func dailyTile() -> some View {
        padding(14)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
            .background(Color(nsColor: .controlBackgroundColor),
                        in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.09), lineWidth: 0.5))
    }
}
