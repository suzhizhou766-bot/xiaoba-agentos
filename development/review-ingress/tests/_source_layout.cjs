'use strict';

const path = require('node:path');

// 使用测试所在树，不通过 cwd 或另外一棵源码树兜底。
function sourceLayout(testDir) {
  const parent = path.dirname(testDir);
  const grandparent = path.dirname(parent);
  if (path.basename(testDir) === 'tests' && path.basename(parent) === 'review-ingress' &&
      path.basename(grandparent) === 'development') {
    return {
      review: path.join(parent, 'xiaoba_review'),
      core: path.join(grandparent, 'integrated-candidate', 'src', 'xiaoba_agentos'),
    };
  }
  if (path.basename(testDir) === 'review_ingress' && path.basename(parent) === '_external_suites' &&
      path.basename(grandparent) === 'tests') {
    const packagedSource = path.join(path.dirname(grandparent), 'src');
    return {
      review: path.join(packagedSource, 'xiaoba_review'),
      core: path.join(packagedSource, 'xiaoba_agentos'),
    };
  }
  throw new Error('Unsupported review-ingress test layout: ' + testDir);
}

module.exports = {sourceLayout};
