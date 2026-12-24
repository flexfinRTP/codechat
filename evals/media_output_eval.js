const fs = require('fs');
const path = require('path');
const embed = require('../static/embed.js');

const cases = JSON.parse(fs.readFileSync(path.join(__dirname, 'media_output_cases.json'), 'utf8'));
const markedStub = {
    parse(text) {
        return String(text)
            .replace(/^# (.*)$/gm, '<h1>$1</h1>')
            .replace(/^## (.*)$/gm, '<h2>$1</h2>')
            .replace(/\n/g, '<br>');
    }
};

let failed = 0;
for (const testCase of cases) {
    const html = embed.formatMessageContent(testCase.input, {
        workspacePath: testCase.workspace || '',
        marked: markedStub,
        Prism: null
    });
    const missing = (testCase.must_include || []).filter((token) => !html.includes(token));
    const unexpected = (testCase.must_exclude || []).filter((token) => html.includes(token));
    if (missing.length || unexpected.length) {
        failed += 1;
        console.error(`FAIL ${testCase.id}`);
        if (missing.length) console.error('  missing:', missing.join(', '));
        if (unexpected.length) console.error('  unexpected:', unexpected.join(', '));
        console.error(html);
    } else {
        console.log(`PASS ${testCase.id}`);
    }
}

if (failed) {
    console.error(`${failed} eval case(s) failed`);
    process.exit(1);
}
console.log(`All ${cases.length} media output evals passed`);
