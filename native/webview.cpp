// WebView2 host for the offline editor. All calls, including destruction, run on
// the Qt STA thread. The view has no filesystem or native scripting proxy.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <dwmapi.h>
#include <ole2.h>
#include <wrl.h>
#include <WebView2.h>
#include <algorithm>
#include <cstring>
#include <deque>
#include <memory>
#include <string>
#include <cwchar>
#include <utility>
#pragma comment(lib, "gdi32.lib")
#pragma comment(lib, "dwmapi.lib")

using Microsoft::WRL::Callback;
using Microsoft::WRL::ComPtr;
using std::wstring;
#define VS_EXPORT extern "C" __declspec(dllexport)

namespace {
constexpr wchar_t host[] = L"verilog-studio.invalid";
constexpr wchar_t page[] = L"https://verilog-studio.invalid/index.html";
constexpr wchar_t english_page[] = L"https://verilog-studio.invalid/index.html?lang=en";
constexpr wchar_t prefix[] = L"https://verilog-studio.invalid/";
constexpr size_t limit = 64u * 1024u * 1024u;
// Notify the owning Qt widget without exposing a pointer or a payload in a window message.
constexpr UINT messages_waiting = WM_APP + 0x319;

struct WString {
    LPWSTR value = nullptr;
    ~WString() { CoTaskMemFree(value); }
};

struct View : std::enable_shared_from_this<View> {
    HWND window = nullptr;
    unsigned group = 0;
    const wchar_t *start_page = page;
    RECT bounds{};
    wstring assets, incoming;
    std::deque<wstring> queue;
    size_t volume = 0;
    bool closed = false, failed = false, visible = false, com = false;
    ComPtr<ICoreWebView2Controller> controller;
    ComPtr<ICoreWebView2> web;
    ComPtr<ICoreWebView2Environment> environment;
    wstring error;
    std::string preview;
    bool capturing = false;
    RECT last_bounds{-1, -1, -1, -1};
    double qt_scale = 0.0, last_zoom = 0.0;
    POINT last_origin{};
    bool positioned = false;
    int shown = -1;

    void fail(HRESULT hr, const wchar_t *where) {
        if (closed || failed) return;
        failed = true;
        wchar_t buf[160]{};
        swprintf_s(buf, L"%s  (0x%08X)", where, static_cast<unsigned>(hr));
        error = buf;
        if (window) PostMessageW(window, messages_waiting, group, 0);
    }

    void push(wstring data) {
        if (failed || closed) return;
        if (data.size() > limit - volume || queue.size() >= 8192) {
            fail(E_OUTOFMEMORY, L"WebView2 message limit");
            return;
        }
        const bool notify = queue.empty();
        volume += data.size();
        queue.emplace_back(std::move(data));
        if (notify && window) PostMessageW(window, messages_waiting, group, 0);
    }

    void resize() {
        if (!controller || closed || !IsWindow(window)) return;
        const int show = visible && bounds.right > bounds.left && bounds.bottom > bounds.top;
        if (qt_scale > 0.0 && bounds.right > bounds.left && bounds.bottom > bounds.top) {
            // Edge already tracks Windows monitor DPI and accessibility text
            // settings. Compensate only for additional application scaling.
            using DpiForWindow = UINT (WINAPI *)(HWND);
            static const auto dpi_for_window = reinterpret_cast<DpiForWindow>(
                GetProcAddress(GetModuleHandleW(L"user32.dll"), "GetDpiForWindow"));
            const UINT dpi = dpi_for_window ? dpi_for_window(window) : 0;
            const double zoom = dpi ? qt_scale * 96.0 / dpi : 1.0;
            if (zoom >= 0.25 && zoom <= 5.0 && zoom != last_zoom &&
                SUCCEEDED(controller->SetBoundsAndZoomFactor(bounds, zoom))) {
                last_zoom = zoom;
                last_bounds = bounds;
            }
        }
        if (!EqualRect(&last_bounds, &bounds) && SUCCEEDED(controller->put_Bounds(bounds))) {
            last_bounds = bounds;
        }
        if (shown != show && SUCCEEDED(controller->put_IsVisible(show))) shown = show;
        POINT origin{};
        if (show && ClientToScreen(window, &origin) &&
            (!positioned || origin.x != last_origin.x || origin.y != last_origin.y) &&
            SUCCEEDED(controller->NotifyParentWindowPositionChanged())) {
            last_origin = origin;
            positioned = true;
        }
    }

    ~View() { close(); }

    void close() {
        if (closed) return;
        closed = true;
        if (controller) controller->Close();
        web.Reset();
        controller.Reset();
        environment.Reset();
        if (com) { OleUninitialize(); com = false; }
    }

    HRESULT attach(ICoreWebView2Controller *ctl) {
        if (closed || !IsWindow(window)) return E_ABORT;
        controller = ctl;
        auto hr = controller->get_CoreWebView2(&web);
        if (FAILED(hr)) return hr;
        ComPtr<ICoreWebView2Settings> settings;
        if (FAILED(hr = web->get_Settings(&settings))) return hr;
        settings->put_IsWebMessageEnabled(TRUE);
        settings->put_AreHostObjectsAllowed(FALSE);
        settings->put_AreDefaultContextMenusEnabled(FALSE);
        settings->put_AreDefaultScriptDialogsEnabled(FALSE);
        settings->put_IsStatusBarEnabled(FALSE);
        settings->put_IsZoomControlEnabled(FALSE);
        settings->put_AreDevToolsEnabled(FALSE);
        ComPtr<ICoreWebView2Settings3> settings3;
        if (SUCCEEDED(settings.As(&settings3))) settings3->put_AreBrowserAcceleratorKeysEnabled(FALSE);
        ComPtr<ICoreWebView2Settings4> settings4;
        if (SUCCEEDED(settings.As(&settings4))) {
            settings4->put_IsGeneralAutofillEnabled(FALSE);
            settings4->put_IsPasswordAutosaveEnabled(FALSE);
        }
        ComPtr<ICoreWebView2Controller4> ctl4;
        if (SUCCEEDED(controller.As(&ctl4))) ctl4->put_AllowExternalDrop(FALSE);
        ComPtr<ICoreWebView2_3> local;
        if (FAILED(hr = web.As(&local))) return hr;
        if (FAILED(hr = local->SetVirtualHostNameToFolderMapping(
                host, assets.c_str(), COREWEBVIEW2_HOST_RESOURCE_ACCESS_KIND_DENY))) return hr;
        EventRegistrationToken token{};
        auto weak = weak_from_this();
        if (FAILED(hr = web->add_NavigationStarting(Callback<ICoreWebView2NavigationStartingEventHandler>(
            [allowed = start_page](ICoreWebView2*, ICoreWebView2NavigationStartingEventArgs *arg) -> HRESULT {
                WString url;
                arg->get_Uri(&url.value);
                if (!url.value || wcscmp(url.value, allowed)) arg->put_Cancel(TRUE);
                return S_OK;
            }).Get(), &token))) return hr;

        if (FAILED(hr = web->add_NewWindowRequested(Callback<ICoreWebView2NewWindowRequestedEventHandler>(
            [](ICoreWebView2*, ICoreWebView2NewWindowRequestedEventArgs *arg) -> HRESULT {
                arg->put_Handled(TRUE);
                return S_OK;
            }).Get(), &token))) return hr;

        if (FAILED(hr = web->add_PermissionRequested(Callback<ICoreWebView2PermissionRequestedEventHandler>(
            [](ICoreWebView2*, ICoreWebView2PermissionRequestedEventArgs *arg) -> HRESULT {
                arg->put_State(COREWEBVIEW2_PERMISSION_STATE_DENY);
                return S_OK;
            }).Get(), &token))) return hr;
        // Only the packaged, read-only resources may be requested by this document.
        if (FAILED(hr = web->AddWebResourceRequestedFilter(L"*", COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL))) return hr;
        if (FAILED(hr = web->add_WebResourceRequested(Callback<ICoreWebView2WebResourceRequestedEventHandler>(
            [weak](ICoreWebView2*, ICoreWebView2WebResourceRequestedEventArgs *arg) -> HRESULT {
                auto self = weak.lock();
                if (!self || self->closed) return S_OK;
                WString url;
                ComPtr<ICoreWebView2WebResourceRequest> request;
                if (SUCCEEDED(arg->get_Request(&request))) request->get_Uri(&url.value);
                if (url.value && !wcsncmp(url.value, prefix, wcslen(prefix))) return S_OK;
                ComPtr<ICoreWebView2WebResourceResponse> no;
                auto r = self->environment->CreateWebResourceResponse(nullptr,403,L"Offline",L"", &no);
                if (SUCCEEDED(r)) arg->put_Response(no.Get());
                return S_OK;
            }).Get(), &token))) return hr;

        if (FAILED(hr = web->add_WebMessageReceived(Callback<ICoreWebView2WebMessageReceivedEventHandler>(
            [weak](ICoreWebView2*, ICoreWebView2WebMessageReceivedEventArgs *arg) -> HRESULT {
                auto self = weak.lock();
                if (!self || self->closed) return S_OK;
                WString source, data;
                if (FAILED(arg->get_Source(&source.value)) || !source.value ||
                    wcscmp(source.value, self->start_page)) return S_OK;
                if (SUCCEEDED(arg->get_WebMessageAsJson(&data.value)) && data.value) {
                    try { self->push(data.value); }
                    catch (...) { self->fail(E_OUTOFMEMORY, L"Message queue"); }
                }
                return S_OK;
            }).Get(), &token))) return hr;

        web->add_ProcessFailed(Callback<ICoreWebView2ProcessFailedEventHandler>(
            [weak](ICoreWebView2*, ICoreWebView2ProcessFailedEventArgs*) -> HRESULT {
                if (auto self = weak.lock()) self->fail(E_FAIL,L"WebView2 process stopped");
                return S_OK;
            }).Get(), &token);
        web->add_NavigationCompleted(Callback<ICoreWebView2NavigationCompletedEventHandler>(
            [weak](ICoreWebView2*, ICoreWebView2NavigationCompletedEventArgs *arg) -> HRESULT {
                BOOL ok = TRUE;
                arg->get_IsSuccess(&ok);
                if (!ok) {
                    auto self = weak.lock();
                    if (self) self->fail(E_FAIL, L"Local editor page");
                }
                return S_OK;
            }).Get(), &token);
        resize();
        return web->Navigate(start_page);
    }

    void start(const wchar_t *folder) {
        auto result = OleInitialize(nullptr);
        if (FAILED(result)) { fail(result,L"COM initialization"); return; }
        com = true;
        auto weak = weak_from_this();
        result = CreateCoreWebView2EnvironmentWithOptions(nullptr, folder, nullptr,
            Callback<ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler>(
            [weak](HRESULT hr, ICoreWebView2Environment *env) -> HRESULT {
                auto self = weak.lock();
                if (!self || self->closed) return S_OK;
                if (FAILED(hr) || !env) { self->fail(hr,L"WebView2 runtime"); return S_OK; }
                self->environment = env;
                hr = env->CreateCoreWebView2Controller(self->window,
                    Callback<ICoreWebView2CreateCoreWebView2ControllerCompletedHandler>(
                    [weak](HRESULT status, ICoreWebView2Controller *ctl) -> HRESULT {
                        auto s = weak.lock();
                        if (!s || s->closed) { if (ctl) ctl->Close(); return S_OK; }
                        if (FAILED(status) || !ctl) { s->fail(status,L"WebView2 controller"); return S_OK; }
                        status = s->attach(ctl);
                        if (FAILED(status)) s->fail(status,L"WebView2 settings");
                        return S_OK;
                    }).Get());
                if (FAILED(hr)) self->fail(hr,L"Create controller");
                return S_OK;
            }).Get());
        if (FAILED(result)) fail(result,L"Start environment");
    }
};

using Ref = std::shared_ptr<View>;
View &get(void *ptr) noexcept { return **static_cast<Ref*>(ptr); }
}  // namespace

VS_EXPORT unsigned vs_webview_abi() noexcept { return 5; }

VS_EXPORT void *vs_webview_open(HWND hwnd, const wchar_t *assets, const wchar_t *profile, unsigned group, unsigned english) noexcept {
    if (!assets || !profile || !IsWindow(hwnd)) return nullptr;
    try {
        auto ref = std::make_unique<Ref>(std::make_shared<View>());
        auto &v = **ref;
        v.window = hwnd;
        v.group = group;
        v.start_page = english ? english_page : page;
        v.assets = assets;
        v.start(profile);
        return ref.release();
    } catch (...) { return nullptr; }
}

VS_EXPORT void vs_webview_bounds(void *ptr, int visible, int left, int top, int right, int bottom) noexcept {
    auto &v = get(ptr);
    v.bounds = {left, top, right, bottom};
    v.visible = visible != 0;
    v.resize();
}

VS_EXPORT void vs_webview_scaled_bounds(void *ptr, int visible, int left, int top,
                                        int right, int bottom, double scale) noexcept {
    if (!ptr) return;
    get(ptr).qt_scale = scale;
    vs_webview_bounds(ptr, visible, left, top, right, bottom);
}

// Reuse only this STA's already painted Qt client. Never use a screen DC,
// CAPTUREBLT or a window supplied by a message. Exclude native editor children
// on the destination too (a source DC's clipping region does not apply).
VS_EXPORT int vs_webview_controls(void *ptr, unsigned *pixels, int width, int height) noexcept {
    if (!ptr || !pixels || width <= 0 || height <= 0 ||
        static_cast<size_t>(width) * height > 12 * 1024 * 1024) return 0;
    auto &v = get(ptr);
    const HWND hwnd = v.window;
    RECT client{};
    BOOL composed = FALSE;
    if (!hwnd || v.closed || !v.visible || GetWindowThreadProcessId(hwnd, nullptr) != GetCurrentThreadId() ||
        !IsWindowVisible(hwnd) || IsIconic(hwnd) || !GetClientRect(hwnd, &client) ||
        client.right != width || client.bottom != height || GetUpdateRect(hwnd, nullptr, FALSE) ||
        !(GetWindowLongPtrW(hwnd, GWL_STYLE) & WS_CLIPCHILDREN) ||
        (GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & WS_EX_NOREDIRECTIONBITMAP) ||
        FAILED(DwmIsCompositionEnabled(&composed)) || !composed) return 0;
    const HDC source = GetDC(hwnd);
    if (!source) return 0;
    const HDC dest = CreateCompatibleDC(source);
    BITMAPINFO info{};
    auto &head = info.bmiHeader;
    head.biSize = sizeof(head);
    head.biWidth = width;
    head.biHeight = -height;
    head.biPlanes = 1;
    head.biBitCount = 32;
    void *bits = nullptr;
    const HBITMAP dib = dest ? CreateDIBSection(source, &info, DIB_RGB_COLORS, &bits, nullptr, 0) : nullptr;
    const HGDIOBJ old = dib ? SelectObject(dest, dib) : nullptr;
    bool ok = bits && old && old != HGDI_ERROR && WindowFromDC(source) == hwnd;
    if (ok) {
        // Excluded pixels are deterministic, including on remote displays.
        ok = PatBlt(dest, 0, 0, width, height, BLACKNESS) != FALSE;
        // GetWindow enumerates only direct children of the workbench.
        for (HWND child = GetWindow(hwnd, GW_CHILD); child; child = GetWindow(child, GW_HWNDNEXT)) {
            if (!IsWindowVisible(child)) continue;
            RECT box{};
            if (!GetWindowRect(child, &box)) { ok = false; break; }
            SetLastError(0);
            if (!MapWindowPoints(nullptr, hwnd, reinterpret_cast<POINT*>(&box), 2) && GetLastError()) {
                ok = false;
                break;
            }
            if (ExcludeClipRect(dest, box.left, box.top, box.right, box.bottom) == ERROR) {
                ok = false;
                break;
            }
        }
        if (ok && BitBlt(dest, 0, 0, width, height, source, 0, 0, SRCCOPY) && GdiFlush()) {
            const auto *src = static_cast<const unsigned*>(bits);
            const auto count = static_cast<size_t>(width) * height;
            for (size_t i = 0; i < count; ++i) pixels[i] = src[i] | 0xff000000u;
        } else ok = false;
    }
    if (old && old != HGDI_ERROR) SelectObject(dest, old);
    if (dib) DeleteObject(dib);
    if (dest) DeleteDC(dest);
    ReleaseDC(hwnd, source);
    return ok ? 1 : 0;
}

// Each command is a physical-pixel rectangle with a source offset, or a
// solid RGB fill when op[6] is nonzero. Input and output are detached RGB32.
VS_EXPORT int vs_webview_blit(unsigned *dst, int dw, int dh, const unsigned *src, int sw, int sh,
                              const int *commands, int count) noexcept {
    constexpr int maxdim = 65536;
    auto size_ok = [](int x, int y) {
        return x > 0 && y > 0 && x <= maxdim && y <= maxdim &&
               static_cast<size_t>(x) * y <= 12 * 1024 * 1024;
    };
    if (!dst || !src || dst == src || !commands || !size_ok(dw, dh) ||
        !size_ok(sw, sh) || count <= 0 || count > 16384) return 0;
    for (int i = 0; i < count; ++i) {
        const auto *op = commands + i * 7;
        const int x = op[0], y = op[1], w = op[2], h = op[3], sx = op[4], sy = op[5];
        for (int j = 0; j < 6; ++j) if (op[j] < -maxdim || op[j] > maxdim) return 0;
        if (w <= 0 || h <= 0) continue;
        const unsigned color = static_cast<unsigned>(op[6]);
        const int l = color ? std::max(0, -x) : std::max({0, -x, -sx});
        const int t = color ? std::max(0, -y) : std::max({0, -y, -sy});
        const int r = color ? std::min(w, dw - x) : std::min({w, dw - x, sw - sx});
        const int b = color ? std::min(h, dh - y) : std::min({h, dh - y, sh - sy});
        if (l >= r || t >= b) continue;
        for (int row = t; row < b; ++row) {
            auto *line = dst + (y + row) * dw + (x + l);
            if (color) std::fill_n(line, r-l, color | 0xff000000u);
            else std::memcpy(line, src + (sy + row) * sw + (sx + l), (r-l) * sizeof(unsigned));
        }
    }
    return 1;
}

// Only the Qt workbench's own client area. It keeps child clipping and the
// native WebViews stay live above the cached, opaque RGB32 control layers.
VS_EXPORT int vs_webview_present(void *ptr, const void *pixels, int width, int height) noexcept {
    if (!ptr) return 0;
    auto &v = get(ptr);
    if (!pixels || v.closed || !v.visible || !IsWindow(v.window) || width <= 0 || height <= 0 ||
        static_cast<size_t>(width) * height > 12 * 1024 * 1024) return 0;
    RECT client{};
    if (!GetClientRect(v.window, &client) || client.right <= 0 || client.bottom <= 0 ||
        client.right > width || client.bottom > height) return 0;
    if (!(GetWindowLongPtrW(v.window, GWL_STYLE) & WS_CLIPCHILDREN)) return 0;
    BITMAPINFO info{};
    auto &head = info.bmiHeader;
    head.biSize = sizeof(head);
    head.biWidth = width;
    // Keep the padded row stride but submit just the occupied scan lines.
    head.biHeight = -client.bottom;
    head.biPlanes = 1;
    head.biBitCount = 32;
    head.biCompression = BI_RGB;
    auto dc = GetDC(v.window);
    if (!dc) return 0;
    const int lines = SetDIBitsToDevice(dc, 0, 0, client.right, client.bottom,
                                      0, 0, 0, client.bottom, pixels, &info, DIB_RGB_COLORS);
    ReleaseDC(v.window, dc);
    return lines == client.bottom;
}

VS_EXPORT int vs_webview_send(void *ptr, const wchar_t *value) noexcept {
    auto &v = get(ptr);
    return value && !v.closed && !v.failed && v.web && SUCCEEDED(v.web->PostWebMessageAsJson(value));
}

VS_EXPORT void vs_webview_focus(void *ptr) noexcept {
    auto &v = get(ptr);
    if (v.controller && v.visible) v.controller->MoveFocus(COREWEBVIEW2_MOVE_FOCUS_REASON_PROGRAMMATIC);
}

VS_EXPORT const wchar_t *vs_webview_receive(void *ptr) noexcept {
    auto &v = get(ptr);
    if (v.queue.empty()) return nullptr;
    v.incoming = std::move(v.queue.front());
    v.volume -= v.incoming.size();
    v.queue.pop_front();
    return v.incoming.c_str();
}

VS_EXPORT const wchar_t *vs_webview_error(void *ptr) noexcept {
    auto &v = get(ptr);
    return v.failed ? v.error.c_str() : nullptr;
}

// Host-side capture used by the desktop's integration tests. The page cannot request it.
VS_EXPORT int vs_webview_preview(void *ptr) noexcept {
    auto &v = get(ptr);
    if (!v.web || v.capturing || !v.visible) return 0;
    v.preview.clear();
    ComPtr<IStream> stream;
    if (FAILED(CreateStreamOnHGlobal(nullptr, TRUE, &stream))) return 0;
    auto weak = v.weak_from_this();
    v.capturing = true;
    auto hr = v.web->CapturePreview(COREWEBVIEW2_CAPTURE_PREVIEW_IMAGE_FORMAT_PNG, stream.Get(),
        Callback<ICoreWebView2CapturePreviewCompletedHandler>([weak,stream](HRESULT status)->HRESULT {
            auto self = weak.lock();
            if (!self || self->closed) return S_OK;
            self->capturing = false;
            HGLOBAL mem{};
            STATSTG st{};
            if (SUCCEEDED(status) && SUCCEEDED(stream->Stat(&st, STATFLAG_NONAME)) &&
                st.cbSize.QuadPart > 0 && st.cbSize.QuadPart < limit &&
                SUCCEEDED(GetHGlobalFromStream(stream.Get(), &mem)) && GlobalSize(mem)>=st.cbSize.QuadPart) {
                auto data = static_cast<const char*>(GlobalLock(mem));
                if (data) {
                    try { self->preview.assign(data, static_cast<size_t>(st.cbSize.QuadPart)); }
                    catch (...) { self->preview.clear(); }
                    GlobalUnlock(mem);
                }
            }
            return S_OK;
        }).Get());
    if (FAILED(hr)) v.capturing = false;
    return SUCCEEDED(hr);
}

VS_EXPORT size_t vs_webview_png(void *ptr, const char **data) noexcept {
    auto &v = get(ptr);
    if (v.capturing || v.preview.empty()) return 0;
    *data = v.preview.data();
    return v.preview.size();
}

VS_EXPORT void vs_webview_close(void *ptr) noexcept {
    if (!ptr) return;
    get(ptr).close();
    delete static_cast<Ref*>(ptr);
}
