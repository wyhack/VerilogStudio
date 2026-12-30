// Present only. All project analysis, code generation and AI requests live in the host.
export function registerLanguages(m, styles, getContext, lookup) {
    const L=m.languages
    const E=m.editor
    E.defineTheme('verilog-studio', {
        base:'vs-dark',inherit:true,
        rules:[
            {token:'comment',foreground:'8096AA'},
            {token:'keyword',foreground:'C7A1FF',fontStyle:'bold'},
            {token:'type',foreground:'6EC9EB'},
            {token:'macro',foreground:'F9ABA4'},
            {token:'number',foreground:'F4BF7D'},
            {token:'string',foreground:'A8D59D'},
            {token:'name',foreground:'55DBBA',fontStyle:'bold'},
            {token:'port',foreground:'85B5FF'},
            {token:'constant',foreground:'FFD692'},
            {token:'operator',foreground:'A7B4CA'}
        ],
        colors:{
            'editor.background':'#10151E','editor.foreground':'#DCE6F1','editorCursor.foreground':'#60E4C1',
            'editorLineNumber.foreground':'#637D94','editorLineNumber.activeForeground':'#CDE7FF',
            'editor.lineHighlightBackground':'#1B2634','editor.selectionBackground':'#2D5067',
            'editor.inactiveSelectionBackground':'#253A4C','editor.selectionHighlightBackground':'#2F506544',
            'editorIndentGuide.background1':'#273444','editorIndentGuide.activeBackground1':'#4B6980',
            'editorGutter.background':'#10151E','editorWidget.background':'#192431',
            'editorWidget.border':'#354B60','editorSuggestWidget.selectedBackground':'#22465D',
            'editorSuggestWidget.highlightForeground':'#5EDDBC','editorWarning.foreground':'#F3BC6D',
            'editorError.foreground':'#F7808E','editorOverviewRuler.border':'#00000000',
            'editorHoverWidget.background':'#172331','editorHoverWidget.border':'#384C60',
            'minimap.background':'#10151E','editorBracketMatch.border':'#52DDBA',
            'editor.findMatchBackground':'#84623D','editor.findMatchHighlightBackground':'#66553D80',
            'scrollbarSlider.background':'#475D745E','scrollbarSlider.hoverBackground':'#536D8999',
            'focusBorder':'#49D9B1','input.background':'#0F1620','input.border':'#33465A',
            'menu.background':'#192431','menu.foreground':'#E1EDFA','menu.selectionBackground':'#245068',
            'list.activeSelectionBackground':'#22465D','list.highlightForeground':'#5EDDBC'
        }
    })
    for(const lang of ['verilog','systemverilog','vhdl','xdc','plain']) {
        L.register({id:lang})
        const hdl=lang==='verilog' || lang==='systemverilog'
        const vhdl=lang==='vhdl', xdc=lang==='xdc'
        const comment=vhdl?'--':xdc?'#':'//'
        const openPairs=[['(',')'],['[',']'],['{','}']]
        L.setLanguageConfiguration(lang,{
            comments:{lineComment:comment,...(hdl?{blockComment:['/*','*/']}:{})},
            brackets:openPairs,
            autoClosingPairs:[...openPairs,['"','"']].map(([open,close])=>({open,close,notIn:['comment','string']})),
            surroundingPairs:[...openPairs,['"','"']].map(([open,close])=>({open,close})),
            wordPattern:/[a-zA-Z_$][\w$]*|\d+(?:'[sS]?[bBoOdDhH][\w?]+)?/g,
            indentationRules:{
                increaseIndentPattern: /(?:\b(?:begin|fork|generate)\b(?:\s*:\s*\w+)?|(?:case[xz]?)\s*\(.*\)|[(\[{])\s*(?:\/\/.*)?$/,
                decreaseIndentPattern: /^\s*(?:end(?:case|generate|module|function|task)?\b|join\b|[)\]}])/
            }
        })
        if(lang!=='plain'){
            const root=[
                [vhdl?/--.*$/:xdc?/#.*$/:/\/\/.*$/,'comment'],
                ...(!vhdl&&!xdc?[[/\/\*/,'comment','@block']]:[]),
                [/"(?:\\.|[^"\\])*"?/,'string'],
                [/`[a-zA-Z_$][\w$]*/,'macro'],
                [/\$[A-Za-z_][\w$]*/,'name'],
                [/(?:\d[\d_]*)?'[sS]?[bBoOdDhH][\da-fA-F_?xXzZ]+|\b\d+(?:\.\d+)?\b/,'number'],
                [/\.[A-Za-z_][\w$]*(?=\s*\()/,'port'],
                [/(\b(?:module|function|package|entity|architecture|interface|task))(\s+)([\w$]+)/,['keyword','','name']],
                [/[A-Za-z_][\w$]*/,{cases:{'@types':'type','@keywords':'keyword','[A-Z_][A-Z_0-9]*':'constant','@default':'identifier'}}],
                [/[~!%^&*+\-=|<>?:/]+/,'operator']
            ]
            L.setMonarchTokensProvider(lang,{
                ignoreCase:vhdl,
                types:vhdl?styles.vTypes:xdc?[]:styles.types,
                keywords:vhdl?styles.vWords:xdc?styles.xdc:styles.words,
                tokenizer:{root,block:[[/[^*/]+/,'comment'],[/\*\//,'comment','@pop'],[/[*/]/,'comment']]}
            })
        }
        if(hdl) L.registerFoldingRangeProvider(lang,{
            provideFoldingRanges(model,_context,cancel){
                const stack=[],rows=[]
                if(model.getLineCount()>100000)return []
                const opens={module:'endmodule',begin:'end',function:'endfunction',task:'endtask',case:'endcase',
                    casex:'endcase',casez:'endcase',generate:'endgenerate',interface:'endinterface',package:'endpackage',fork:'join'}
                let block=false
                for(let i=1;i<=model.getLineCount();i++){
                    if(cancel.isCancellationRequested)return []
                    const s=model.getLineContent(i)
                    const re=/\/\/|\/\*|\*\/|"(?:\\.|[^"\\])*"|\b(?:module|begin|function|task|case[xz]?|generate|interface|package|fork|join(?:_none|_any)?|end(?:case|module|function|task|generate|package|interface)?)\b/g
                    for(const item of s.matchAll(re)){
                        const k=item[0]
                        if(block){if(k==='*/')block=false;continue}
                        if(k==='//')break
                        if(k==='/*'){block=true;continue}
                        if(opens[k])stack.push([i,opens[k]])
                        else if(stack.length && stack.at(-1)[1]===(k.startsWith('join')?'join':k)){
                            const [start]=stack.pop()
                            if(i>start+1)rows.push({start,end:i})
                        }
                    }
                }
                return rows
            }
        })
        L.registerCompletionItemProvider(lang,{
            triggerCharacters:['.','`','$'],
            async provideCompletionItems(model,pos,_context,cancel){
                const current=getContext()
                const word=model.getWordUntilPosition(pos)
                const prefix=model.getLineContent(pos.lineNumber).slice(0,word.startColumn-1)
                const version=model.getVersionId()
                if(hdl&&/\.[ \t]*$/.test(prefix)){
                    const fields=await lookup(model,pos)
                    if(cancel.isCancellationRequested||model.isDisposed()||model.getVersionId()!==version)return
                    if(fields){
                        const end=model.getWordAtPosition(pos)?.endColumn??pos.column
                        const range=new m.Range(pos.lineNumber,word.startColumn,pos.lineNumber,end)
                        const suggestions=fields.items.map(([label,detail],n)=>{
                            const insert=fields.hasArgs?label:label.padEnd(fields.pad).replaceAll('$','\\$')+'($0)'
                            return {label:{label,description:detail},detail:fields.module+'  ·  '+detail,
                                kind:fields.parameter?L.CompletionItemKind.Constant:L.CompletionItemKind.Field,
                                range,sortText:'0'+String(n).padStart(6,'0'),filterText:label,insertText:insert,
                                insertTextRules:fields.hasArgs?0:L.CompletionItemInsertTextRule.InsertAsSnippet}
                        })
                        return {suggestions}
                    }
                }
                const range=new m.Range(pos.lineNumber,word.startColumn,pos.lineNumber,pos.column)
                const K=L.CompletionItemKind
                const suggestions=[]
                const low=word.word.toLowerCase()
                for (const x of current.completions||[]){
                    const [label,category,snippet,detail]=x
                    if (low && !label.toLowerCase().includes(low))continue
                    const kind=({module:K.Module,keyword:K.Keyword,type:K.Class,port:K.Field,snippet:K.Snippet})[category]??K.Variable
                    suggestions.push({label,kind,range,detail,insertText:snippet||label,
                        sortText:(category==='keyword'?'2':category==='snippet'?'0':'1')+label,
                        insertTextRules:snippet?L.CompletionItemInsertTextRule.InsertAsSnippet:0})
                    if(suggestions.length>=1500)break
                }
                return {suggestions}
            }
        })
        L.registerHoverProvider(lang,{
            async provideHover(model,pos,cancel){
                const word=model.getWordAtPosition(pos)
                if(!word)return
                const name=word.word
                let info=(getContext().hover||{})[name]
                if(hdl && /\.[ \t]*$/.test(model.getLineContent(pos.lineNumber).slice(0,word.startColumn-1))){
                    const fields=await lookup(model,{lineNumber:pos.lineNumber,column:word.startColumn})
                    if(cancel.isCancellationRequested||model.isDisposed())return
                    const binding=fields?.items.find(x=>x[0]===name)
                    if(binding)info=fields.module+'\n'+binding[1]
                }
                if(typeof info!=='string'||!info)return
                return {range:new m.Range(pos.lineNumber,word.startColumn,pos.lineNumber,word.endColumn),
                    contents:[{value:'```'+lang+'\n'+info.replaceAll('`',' ' )+'\n```',isTrusted:false,supportHtml:false}]}
            }
        })
    }
}
