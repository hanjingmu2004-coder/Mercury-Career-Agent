const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const {createBackend}=require('./backend');
const root = path.resolve(__dirname,'../frontend');
const mime = {'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8','.png':'image/png','.jpg':'image/jpeg','.webp':'image/webp','.svg':'image/svg+xml','.mp4':'video/mp4','.ttf':'font/ttf'};
const port = Number(process.env.PORT || 5173);
function createServer(options={}){const backend=createBackend(options);return http.createServer(async(req,res)=>{
  res.setHeader('X-Content-Type-Options','nosniff');res.setHeader('Referrer-Policy','no-referrer');
  let pathname;try{pathname=decodeURIComponent(new URL(req.url,'http://localhost').pathname)}catch{res.writeHead(400).end();return}
  if(pathname.startsWith('/api/')){res.setHeader('Content-Type','application/json; charset=utf-8');res.setHeader('Cache-Control','no-store');try{if(!['GET','POST'].includes(req.method))throw Object.assign(Error('Method not allowed'),{status:405});if(req.method==='POST'&&req.headers.origin&&req.headers.origin!==`http://${req.headers.host}`&&req.headers.origin!==`https://${req.headers.host}`)throw Object.assign(Error('Invalid origin'),{status:403});let body={};if(req.method==='POST'){if(!req.headers['content-type']?.startsWith('application/json'))throw Object.assign(Error('JSON required'),{status:415});let content='';for await(const chunk of req){content+=chunk;if(content.length>250000)throw Object.assign(Error('Request too large'),{status:413})}try{body=JSON.parse(content||'{}');if(!body||typeof body!=='object'||Array.isArray(body))throw Error()}catch{throw Object.assign(Error('Invalid JSON'),{status:400})}}const result=await backend.api(req,res,new URL(req.url,'http://localhost'),body);res.end(JSON.stringify(result))}catch(e){res.statusCode=e.status||500;res.end(JSON.stringify({error:e.status?e.message:'Internal server error'}));if(!e.status)console.error(e.message)}return}
  const file=path.resolve(root,'.'+(pathname==='/'?'/index.html':pathname));
  const allowed=new Set(['index.html','mercury.css','product-hero.css','cinema.js','platform.css','platform.js','assets/terrain-data.js','assets/mercury-cockpit-frame.png','assets/mercury-orbit.png','assets/explorer.svg','assets/mercury-pixel.ttf','assets/mercury-cockpit.png']);
  if(!file.startsWith(root+path.sep)||!mime[path.extname(file)]||!allowed.has(path.relative(root,file).split(path.sep).join('/'))){res.writeHead(404).end('Not found');return}
  fs.readFile(file,(err,data)=>{if(err){res.writeHead(404).end('Not found');return}res.writeHead(200,{'Content-Type':mime[path.extname(file)]});res.end(data)});
})}
if(require.main===module)createServer().listen(port,'127.0.0.1',()=>console.log(`Mercury: http://localhost:${port}`));
module.exports={createServer};
