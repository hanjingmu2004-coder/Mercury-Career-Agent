const fs = require('node:fs');

fs.copyFileSync('src/package.json', 'dist/package.json');
