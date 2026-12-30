import {translate as t} from './locale.js'
import * as m from 'monaco-editor/editor/editor.main.js'
import './style.css'
import {registerLanguages} from './languages.js'

const bridge=window.chrome.webview
const root=document.getElementById('editor')
self.MonacoEnvironment={getWorker:()=>new Worker('worker.js',{name:'Verilog Studio'})}
let editor=null, session=null, model=null, quiet=false, decorations, proposal=null
const saved=new Map()
const send=(kind,payload={})=>bridge.postMessage({kind,id:session?.id||'',epoch:session?.epoch||0,
    seq:session?.seq||0,caretVersion:session?.caretVersion||0,...payload})
window.addEventListener('error',e=>send('error',{message:String(e.message||'Editor error').slice(0,220)}))
window.addEventListener('unhandledrejection',e=>{
    const reason=String(e.reason||'')
    if(!/Cancel|dispose/i.test(reason))send('error',{message:reason.slice(0,220)})
})
let pending=[]
function flushEdits(){
    if(!pending.length)return
    const batches=pending
    pending=[]
    session.seq++
    send('edit',{batches,size:model.getValueLength(),...selection()})
}
let nextLookup=0
const lookupJobs=new Map()
function lookup(model,pos){
    if(quiet||!session||!model||lookupJobs.size>32)return Promise.resolve(null)
    flushEdits()
    const job=++nextLookup
    return new Promise(resolve=>{
        const timer=setTimeout(()=>{lookupJobs.delete(job);resolve(null)},1600)
        lookupJobs.set(job,value=>{clearTimeout(timer);lookupJobs.delete(job);resolve(value)})
        send('lookup',{job,offset:model.getOffsetAt(pos)})
    })
}
function selection(){
    const sel=editor.getSelection()
    if(!sel||!model)return {}
    return {anchor:model.getOffsetAt(sel.getSelectionStart()),position:model.getOffsetAt(sel.getPosition()),
        cursors:editor.getSelections().length}
}
function position(payload,reveal=false){
    if(!model || !Number.isInteger(payload.position))return
    const a=model.getPositionAt(payload.anchor??payload.position)
    const b=model.getPositionAt(payload.position)
    const sel=new m.Selection(a.lineNumber,a.column,b.lineNumber,b.column)
    if(!editor.getSelection()?.equalsSelection(sel))editor.setSelection(sel)
    if(reveal)editor.revealPositionInCenterIfOutsideViewport(b,m.editor.ScrollType.Immediate)
}
function markers(data){
    const flags=[],strips=[]
    for(const [k,row,column,message,source] of data||[]){
        if(row<1||row>model.getLineCount())continue
        const start=Math.min(Math.max(1,column),model.getLineMaxColumn(row))
        const word=model.getWordAtPosition({lineNumber:row,column:start})
        flags.push({message,source,severity:k===1?m.MarkerSeverity.Error:k===2?m.MarkerSeverity.Warning:m.MarkerSeverity.Info,
            startLineNumber:row,endLineNumber:row,
            startColumn:word?.startColumn||start,endColumn:word?.endColumn||Math.min(start+2,model.getLineMaxColumn(row))})
        strips.push({range:new m.Range(row,1,row,1),options:{isWholeLine:true,
            linesDecorationsClassName:k===1?'vs-issue-fault':'vs-issue-note'}})
    }
    m.editor.setModelMarkers(model,'VerilogStudio',flags)
    decorations.set(strips)
}
function clearOffer(){
    if(proposal)editor.removeContentWidget(proposal)
    proposal=null
}
function offer(text){
    clearOffer()
    if(!text)return
    const node=document.createElement('div')
    node.className='vs-proposal'
    const title=document.createElement('b')
    title.textContent=t('AI 补全      Tab 接受   ·   Esc 取消', 'AI suggestion      Tab accept   ·   Esc dismiss')
    node.append(title,document.createTextNode(text))
    const pos=editor.getPosition()
    const pref=m.editor.ContentWidgetPositionPreference
    proposal={getId:()=> 'vs.proposal',getDomNode:()=>node,getPosition:()=>({position:pos,preference:[pref.BELOW,pref.ABOVE]})}
    editor.addContentWidget(proposal)
}
let mapTimer=0
function configure(config){
    clearTimeout(mapTimer)
    session.config={...session.config,...config}
    const c=session.config
    session.mapVisible=!!c.map&&root.clientWidth>760
    editor.updateOptions({fontSize:c.font,lineHeight:Math.round(c.font*1.42),
        minimap:{enabled:session.mapVisible,renderCharacters:false,scale:1,maxColumn:90},
        readOnly:!!c.readOnly,readOnlyMessage:{value:t('当前文件只读', 'This file is read-only')}})
}
function command(name){
    flushEdits()
    if(session)send('command',{name,...selection()})
}
function keyname(e){
    const raw=e.code
    let key=({Backslash:'\\',Minus:'-',Equal:'=',Comma:',',ArrowLeft:'Left',ArrowRight:'Right',Space:'Space',Tab:'Tab',Slash:'/'}[raw]
        ||(/^(Key[A-Z]|Digit[0-9]|F[1-9][0-9]?)$/.test(raw)?raw.replace(/^Key|^Digit/,''):''))
    return (e.ctrlKey?'Ctrl+':'')+(e.altKey?'Alt+':'')+(e.shiftKey?'Shift+':'')+key
}
function init(styles){
    if(editor)return
    registerLanguages(m,styles,()=>session||{},lookup)
    editor=m.editor.create(root,{
        model:null,theme:'verilog-studio',language:'verilog',fontFamily:'"Cascadia Mono",Consolas,"Microsoft YaHei UI",monospace',
        fontSize:16,fontLigatures:false,fontWeight:'400',lineNumbersMinChars:3,automaticLayout:false,
        minimap:{enabled:false},padding:{top:5,bottom:6},scrollBeyondLastLine:false,wordWrap:'off',
        unusualLineTerminators:'off',accessibilitySupport:'auto',renderWhitespace:'selection',renderControlCharacters:true,
        contextmenu:true,links:false,dragAndDrop:true,mouseWheelZoom:false,disableMonospaceOptimizations:true,
        unicodeHighlight:{ambiguousCharacters:false,nonBasicASCII:false,invisibleCharacters:true},
        selectionHighlight:true,bracketPairColorization:{enabled:true},
        stickyScroll:{enabled:false},scrollbar:{verticalScrollbarSize:12,horizontalScrollbarSize:10},
        autoIndent:'full',matchBrackets:'always',folding:true,showFoldingControls:'always',smoothScrolling:false,
        formatOnPaste:false,suggest:{showWords:true,preview:false,snippetsPreventQuickSuggestions:false},
        suggestSelection:'first',tabCompletion:'on',snippetSuggestions:'top',quickSuggestionsDelay:100,
        wordBasedSuggestions:'currentDocument',occurrencesHighlight:'singleFile',lightbulb:{enabled:'off'},
        detectIndentation:false,autoClosingBrackets:'languageDefined',autoClosingQuotes:'languageDefined',
        fixedOverflowWidgets:false,overviewRulerBorder:false,roundedSelection:false
    })
    decorations=editor.createDecorationsCollection()
    for(const [id,label,key,group] of [
        ['def',t('跳转定义    F12', 'Go to Definition    F12'),'F12','1_navigation'],['refs',t('查找引用    Shift+F12', 'Find References    Shift+F12'),'Shift+F12','1_navigation'],
        ['rename',t('重命名符号    F2', 'Rename Symbol    F2'),'F2','1_navigation'],['trace',t('在波形中查找信号', 'Find Signal in Waveforms'),'trace','1_navigation'],
        ['format',t('整理模块例化    Alt+Shift+F', 'Format Instance    Alt+Shift+F'),'Alt+Shift+F','2_change'],
        ['instance',t('生成具名例化', 'Generate Named Instance'),'Ctrl+Alt+I','2_change'],['bench',t('生成 Testbench', 'Generate Testbench'),'Ctrl+Alt+T','2_change'],
        ['ai',t('AI 排查 Bug', 'AI Debug'),'Ctrl+Alt+D','8_ai'],['complete',t('AI 快捷补全', 'AI Quick Completion'),'Ctrl+Alt+Space','8_ai']
    ])editor.addAction({id:'verilog.'+id,label,contextMenuGroupId:group,contextMenuOrder:2,run:()=>command(key)})
    editor.onDidChangeModelContent(event=>{
        if(quiet||!model||!session)return
        clearOffer()
        if(pending.length===0)queueMicrotask(flushEdits)
        pending.push(event.changes.map(x=>[x.rangeOffset,x.rangeLength,x.text]))
    })
    editor.onDidChangeCursorSelection(()=>{
        if(!quiet&&session&&!pending.length){
            clearOffer()
            send('cursor',selection())
        }
    })
    editor.onDidFocusEditorText(()=>{if(session&&!quiet)send('focus',selection())})
    editor.onDidBlurEditorText(()=>{if(session&&!quiet)send('blur',selection())})
    editor.onMouseDown(e=>{
        if(!session||!e.event.ctrlKey||!e.event.leftButton||!e.target.position)return
        if(e.target.type!==m.editor.MouseTargetType.CONTENT_TEXT)return
        editor.setPosition(e.target.position)
        command('F12')
    })
    new ResizeObserver(()=>{
        // Use the same integer CSS viewport as the document-open path.
        // At fractional zoom the observer's contentRect can differ from
        // clientWidth by half a pixel. One observer handles both layout and
        // the minimap, without a second pass using a different rounding rule.
        const width=root.clientWidth, height=root.clientHeight
        const current=editor.getLayoutInfo()
        if(width>0 && height>0 && (current.width!==width || current.height!==height)){
            editor.layout({width,height})
        }
        // Only delay the optional minimap when crossing its width threshold.
        clearTimeout(mapTimer)
        if(!session || session.mapVisible===(!!session.config.map&&width>760))return
        mapTimer=setTimeout(()=>{
            if(session && root.clientWidth>0 &&
                session.mapVisible!==(!!session.config.map&&root.clientWidth>760))configure({})
        },120)
    }).observe(root)
    let chordStarted=-Infinity
    editor.addCommand(m.KeyMod.chord(m.KeyMod.CtrlCmd|m.KeyCode.KeyK,m.KeyMod.CtrlCmd|m.KeyCode.KeyO),
        ()=>command('Ctrl+K, Ctrl+O'))
    window.addEventListener('wheel',e=>{
        if(!session||!e.ctrlKey||e.shiftKey||e.altKey||!e.deltaY)return
        e.preventDefault()
        e.stopImmediatePropagation()
        command(e.deltaY<0?'zoomIn':'zoomOut')
    },{capture:true,passive:false})
    window.addEventListener('keydown',e=>{
        if(!session||e.isComposing||e.keyCode===229)return
        if(e.target instanceof HTMLElement && e.target.closest('.find-widget, .quick-input-widget, .rename-box, .monaco-inputbox'))return
        if(proposal && (e.key==='Tab'||e.key==='Escape')&&!e.ctrlKey&&!e.shiftKey&&!e.altKey){
            e.preventDefault()
            e.stopImmediatePropagation()
            clearOffer()
            command(e.key==='Tab'?'acceptOffer':'cancelOffer')
            return
        }
        if(e.key==='Escape'&&editor.hasTextFocus())command('escape')
        if(e.target instanceof HTMLInputElement)return
        const key=keyname(e)
        if(key==='Ctrl+K'){
            chordStarted=performance.now()
            return
        }
        if(key==='Ctrl+O' && performance.now()-chordStarted<3000){
            chordStarted=-Infinity
            return
        }
        if(!key||!session.shortcuts.includes(key))return
        e.preventDefault()
        e.stopImmediatePropagation()
        command(key)
    },true)
}
function show(data){
    quiet=true
    try {
        for(const pending of [...lookupJobs.values()])pending(null)
        clearOffer()
        const switching=!session || data.id!==session.id
        if(switching&&session&&model){
            saved.set(session.id,editor.saveViewState())
            if(saved.size>60)saved.delete(saved.keys().next().value)
            editor.setModel(null)
            model.dispose()
            model=null
        }
        session={...data,seq:0}
        delete session.text
        if(!model){
            model=m.editor.createModel(data.text,data.language,m.Uri.parse('inmemory://studio/'+data.id))
            model.updateOptions({insertSpaces:true,tabSize:4,indentSize:4})
            editor.setModel(model)
            const prior=saved.get(data.id)
            if(prior)editor.restoreViewState(prior)
        }else if(model.getValue()!==data.text){
            const old=model.getValue()
            const next=data.text
            let a=0,b=0
            const common=Math.min(old.length,next.length)
            while(a<common&&old.charCodeAt(a)===next.charCodeAt(a))a++
            while(b<common-a&&old.charCodeAt(old.length-1-b)===next.charCodeAt(next.length-1-b))b++
            // UTF-16 offsets at the boundaries of an edit must not bisect a surrogate pair.
            if(a>0&&/[\ud800-\udbff]/.test(old[a-1]))a--
            if(b>0&&/[\udc00-\udfff]/.test(old[old.length-b]))b--
            model.applyEdits([{range:m.Range.fromPositions(model.getPositionAt(a),model.getPositionAt(old.length-b)),
                text:next.slice(a,next.length-b),forceMoveMarkers:true}])
        }
        configure(data.config)
        markers(data.markers)
        const previousPos=editor.getPosition()
        const explicitPosition=!switching||!saved.has(data.id)||!previousPos||model.getOffsetAt(previousPos)!==data.position
        position(data,explicitPosition)
        // Qt sends its logical dimensions. Monaco lays out in the WebView's CSS pixels,
        // which can be different after a monitor change or an application scale override.
        const width=root.clientWidth, height=root.clientHeight
        if(width>0 && height>0)editor.layout({width,height})
        else editor.layout(data.bounds)
        if(data.focus)editor.focus()
    } finally {quiet=false}
    send('opened',{...selection(),size:model.getValueLength(),language:model.getLanguageId()})
}
const actions=new Set(['actions.find','editor.action.startFindReplaceAction','editor.action.nextMatchFindAction',
    'editor.action.previousMatchFindAction','editor.action.triggerSuggest','editor.action.commentLine',
    'acceptSelectedSuggestion','hideSuggestWidget','closeFindWidget','editor.action.showHover',
    'editor.action.selectAll','editor.foldAll','editor.unfoldAll','editor.action.insertCursorBelow',
    'editor.action.copyLinesDownAction','editor.action.clipboardCutAction','editor.action.clipboardCopyAction',
    'editor.action.clipboardPasteAction','editor.action.changeAll','editor.action.quickCommand','editor.action.formatDocument'])
bridge.addEventListener('message',event=>{
    const data=event.data
    try{
        if(data.kind==='init'){init(data.styles);send('ready');return}
        if(data.kind==='open'){show(data);return}
        if(data.kind==='forget'){saved.delete(data.id);return}
        if(!session||data.id!==session.id||data.epoch!==session.epoch)return
        switch(data.kind){
            case 'bindings':
                lookupJobs.get(data.job)?.(data.seq===session.seq?data.result:null)
                break
            case 'barrier':
                flushEdits()
                send('barrier',{token:data.token,size:model.getValueLength()})
                break
            case 'selection':
                if(data.seq!==session.seq||data.caretVersion<(session.caretVersion||0))return
                session.caretVersion=data.caretVersion
                quiet=true
                try{position(data,data.reveal)}finally{quiet=false}
                send('cursor',selection())
                break
            case 'config':configure(data.config);break
            case 'meta':
                session.completions=data.completions
                session.hover=data.hover
                markers(data.markers)
                break
            case 'offer':offer(data.text);break
            case 'shortcut':
                if(data.seq===session.seq&&['Tab','Escape','F5','F7','F11','F12','KeyS','KeyZ','KeyY'].includes(data.code)){
                    const name=data.code.startsWith('Key')?data.code.slice(-1).toLowerCase():data.code
                    const target=data.target==='active'?document.activeElement:window
                    target.dispatchEvent(new KeyboardEvent('keydown',{key:name,code:data.code,bubbles:true,cancelable:true,
                        ctrlKey:!!data.ctrl,shiftKey:!!data.shift}))
                }
                break
            case 'type':
                if(data.seq===session.seq&&!session.config.readOnly&&typeof data.text==='string'){
                    editor.focus()
                    editor.trigger('keyboard','type',{text:data.text})
                }
                break
            case 'focus':editor.focus();break
            case 'action':
                if(actions.has(data.name)){editor.focus();editor.trigger('keyboard',data.name,null)}
                break
            case 'inspect':send('snapshot',{uiLanguage:document.documentElement.lang,
                monacoLanguage:globalThis._VSCODE_NLS_LANGUAGE||'en',
                minimap:editor.getLayoutInfo().minimap.minimapWidth>0,
                text:model.getValue(),...selection(),language:model.getLanguageId(),
                choices:[...root.querySelectorAll('.suggest-widget .monaco-list-row')].slice(0,20).map(x=>x.innerText.slice(0,170)),
                markers:m.editor.getModelMarkers({resource:model.uri}).length,focus:editor.hasTextFocus(),
                search:!!root.querySelector('.find-widget.visible'),
                searchFocus:!!document.activeElement?.closest?.('.find-widget'),
                top:editor.getVisibleRanges()[0]?.startLineNumber||1,
                suggest:!!root.querySelector('.suggest-widget.visible'),
                layout:[editor.getLayoutInfo().width,editor.getLayoutInfo().height],
                viewport:[root.clientWidth,root.clientHeight],offer:!!proposal})
                break
        }
    }catch(e){quiet=false;send('error',{message:String(e).slice(0,300)})}
})
send('connected')
