import fs from 'node:fs'
import path from 'node:path'
import {createRequire} from 'node:module'
import {fileURLToPath} from 'node:url'
const root=path.dirname(path.dirname(fileURLToPath(import.meta.url)))
const deps=path.join(root,'.deps','editor')
const req=createRequire(path.join(deps,'package.json'))
const esbuild=req('esbuild')
const outdir=path.join(root,'build','webeditor')
const nodeModules=path.join(deps,'node_modules')
const monaco=path.join(nodeModules,'monaco-editor')
const options={
  bundle:true,format:'iife',target:'chrome109',minify:true,charset:'utf8',legalComments:'inline',
  nodePaths:[nodeModules],loader:{'.ttf':'file'},assetNames:'[name]',logLevel:'info',outdir
}
// Include the editor's own contributions, without loading web language servers and unrelated languages.
const plugin={name:'hardware-languages',setup(build){
  build.onLoad({filter:/[\\/]editor[\\/]editor\.main\.js$/},args=>{
    const lines=fs.readFileSync(args.path,'utf8').split('\n')
    const first=lines.findIndex(s=>s.startsWith("import './contrib/"))
    if(first<0)throw new Error('Unrecognized Monaco editor entry')
    return {contents:lines.slice(first).join('\n'),loader:'js'}
  })
}}
fs.mkdirSync(outdir,{recursive:true})
await esbuild.build({...options,entryPoints:{editor:path.join(root,'web','editor.js')},plugins:[plugin]})
await esbuild.build({...options,entryPoints:{worker:path.join(monaco,'esm/vs/editor/editor.worker.js')}})
fs.copyFileSync(path.join(root,'web','index.html'),path.join(outdir,'index.html'))
