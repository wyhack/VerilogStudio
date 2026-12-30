// Loaded before editor.main so Monaco initializes the requested strings just once.
const english = window.location.search === '?lang=en'
document.documentElement.lang = english ? 'en' : 'zh-CN'
if (!english) require('monaco-editor/nls/lang/zh-cn.js')
export function translate(zh, en) {
    return english ? en : zh
}
