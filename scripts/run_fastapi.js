// Keep npm run dev working while the backend is now Python/FastAPI.
const {spawn,spawnSync}=require('node:child_process');
const path=require('node:path');const fs=require('node:fs');
const root=path.resolve(__dirname,'..');
const candidates=[process.env.MERCURY_PYTHON,path.join(root,'.venv',process.platform==='win32'?'Scripts':'bin',process.platform==='win32'?'python.exe':'python'),process.env.USERPROFILE&&path.join(process.env.USERPROFILE,'anaconda3','python.exe'),'python','python3','py'].filter(Boolean);
const python=candidates.find(p=>(!path.isAbsolute(p)||fs.existsSync(p))&&spawnSync(p,['-c','import fastapi, uvicorn, sqlite3'],{stdio:'ignore'}).status===0);
if(!python){console.error('Install Python dependencies: python -m pip install -r requirements.txt (or set MERCURY_PYTHON).');process.exit(1)}
const args=process.argv.includes('--test')?['-m','pytest','-q','tests']:['-m','uvicorn','mercury.main:app','--host','127.0.0.1','--port',process.env.PORT||'5173'];
const child=spawn(python,args,{stdio:'inherit',cwd:root});
child.on('exit',code=>process.exitCode=code||0);process.on('SIGINT',()=>child.kill('SIGINT'));process.on('SIGTERM',()=>child.kill('SIGTERM'));
