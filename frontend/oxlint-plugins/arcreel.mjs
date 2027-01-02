const BARE_OPACITY_ZERO = /(^|\s)opacity-0(\s|$)/;
const GROUP_HOVER_REVEAL = /\bgroup-hover(?:\/[\w-]+)?:opacity-(?:100|9[05]|80)\b/;

function collectClassGroups(node, out) {
  if (!node) return;
  if (node.type === "Literal" && typeof node.value === "string") {
    out.push({ node, value: node.value });
  } else if (node.type === "TemplateLiteral") {
    const joined = node.quasis.map((q) => q.value.raw).join(" ");
    out.push({ node, value: joined });
    for (const expr of node.expressions) collectClassGroups(expr, out);
  } else if (node.type === "JSXExpressionContainer") {
    collectClassGroups(node.expression, out);
  } else if (node.type === "ConditionalExpression") {
    collectClassGroups(node.consequent, out);
    collectClassGroups(node.alternate, out);
  } else if (node.type === "LogicalExpression") {
    collectClassGroups(node.left, out);
    collectClassGroups(node.right, out);
  } else if (node.type === "CallExpression" || node.type === "ArrayExpression") {
    const items = node.type === "CallExpression" ? node.arguments : node.elements;
    const unconditional = [];
    for (const item of items) {
      if (!item) continue;
      if (item.type === "Literal" && typeof item.value === "string") {
        unconditional.push(item.value);
      } else {
        collectClassGroups(item, out);
      }
    }
    if (unconditional.length > 0) {
      out.push({ node, value: unconditional.join(" ") });
    }
  }
}

export default {
  meta: {
    name: "arcreel",
  },
  rules: {
    "no-ungated-hover-reveal": {
      meta: {
        type: "problem",
        docs: {
          description:
            "Require hover-only opacity-0 reveals to be gated behind @media(hover:hover) so touch devices can access controls.",
        },
        schema: [],
      },
      create(context) {
        return {
          JSXAttribute(attr) {
            if (attr.name?.name !== "className" || !attr.value) return;
            const entries = [];
            collectClassGroups(attr.value, entries);
            for (const { node, value } of entries) {
              if (BARE_OPACITY_ZERO.test(value) && GROUP_HOVER_REVEAL.test(value)) {
                context.report({
                  node,
                  message:
                    "Gate hover-only opacity-0 behind [@media(hover:hover)_and_(pointer:fine)]:opacity-0 so touch devices can see and tap this control.",
                });
              }
            }
          },
        };
      },
    },
  },
};
