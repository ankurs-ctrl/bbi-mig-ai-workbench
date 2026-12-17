// Load whole production TS modules; replace only external service/UI boundaries.
const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');
const ts = require('typescript');
const root = path.resolve(__dirname, '../src');
function createLoader(mocks = {}) {
  const cache = new Map();
  function load(file) {
    if (!path.isAbsolute(file)) file = path.resolve(root, file);
    if (!path.extname(file)) file += fs.existsSync(file + '.ts') ? '.ts' : '.tsx';
    if (cache.has(file)) return cache.get(file).exports;
    const instance = new Module(file, module);
    cache.set(file, instance);
    instance.require = name => {
      if (Object.hasOwn(mocks, name)) return mocks[name];
      if (name.startsWith('@/services/')) return new Proxy({}, {get: () => new Proxy({}, {get: () => () => {throw Error('Unexpected service call');}})});
      if (name.startsWith('@/') || name.startsWith('.')) return load(name.startsWith('@/')
        ? path.resolve(root, name.slice(2)) : path.resolve(path.dirname(file), name));
      return require(name);
    };
    const result = ts.transpileModule(fs.readFileSync(file, 'utf8'), {fileName:file,
      compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX,esModuleInterop:true}});
    instance._compile(result.outputText, file);
    return instance.exports;
  }
  return load;
}
module.exports = {createLoader, root};
