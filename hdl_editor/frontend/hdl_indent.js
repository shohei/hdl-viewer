/* Indentation engine for Verilog and VHDL.
 *
 * computeIndents(lines, lang, opts) walks the source line by line, keeping a stack of open
 * blocks (begin/end, module/endmodule, case/endcase, if/end if, process/end process, parentheses,
 * ...) and returns the indentation (in spaces) every line should have, plus the indentation of a
 * new line typed after the last one.  It is used both for auto-indent on Enter and for Ctrl+I.
 *
 *  - Only leading whitespace is ever changed, so alignment inside a line is kept.
 *  - Continuation lines of a statement that spans several lines keep their offset relative to the
 *    statement's first line (opts.preserve), so hand-aligned ?: chains or with/select stay aligned.
 *  - Lines inside Verilog block comments are left alone.
 */
(function (root) {
  "use strict";

  var V_OPEN = { module: 1, macromodule: 1, function: 1, task: 1, generate: 1, specify: 1,
                 case: 1, casez: 1, casex: 1, fork: 1, primitive: 1, table: 1, config: 1 };
  var V_CLOSE = /^(end(module|function|task|generate|specify|case|primitive|table|config)?|join(_any|_none)?)\b/;
  var V_CONTROL = /^(if|else|for|while|repeat|forever|always(_comb|_ff|_latch)?|initial|final)\b/;
  var V_DONE = /(\bbegin(\s*:\s*\w+)?|\bend\w*|\bjoin\w*|;)$/;

  var H_BEGIN_OWNERS = { architecture: 1, process: 1, function: 1, procedure: 1, block: 1,
                         generate: 1, entity: 1 };

  function leading(s) {
    var n = 0;
    for (var i = 0; i < s.length; i++) {
      if (s[i] === " ") n += 1;
      else if (s[i] === "\t") n += 4;
      else break;
    }
    return n;
  }

  /* Strip comments, strings and character literals so keywords inside them are ignored. */
  function codeOf(line, lang, st) {
    var out = "";
    var i = 0;
    if (lang === "vhdl") {
      line = line.replace(/"[^"]*"/g, '""').replace(/'[^']'/g, "''");
      var c = line.indexOf("--");
      return c >= 0 ? line.slice(0, c) : line;
    }
    while (i < line.length) {
      if (st.inBlock) {
        var e = line.indexOf("*/", i);
        if (e < 0) return out;
        st.inBlock = false;
        i = e + 2;
        out += " ";
        continue;
      }
      var ch = line[i];
      if (ch === "/" && line[i + 1] === "/") break;
      if (ch === "/" && line[i + 1] === "*") { st.inBlock = true; i += 2; continue; }
      if (ch === '"') {
        var j = i + 1;
        while (j < line.length && line[j] !== '"') j += line[j] === "\\" ? 2 : 1;
        out += '""';
        i = j + 1;
        continue;
      }
      out += ch;
      i += 1;
    }
    return out;
  }

  function count(re, s) {
    var m = s.match(re);
    return m ? m.length : 0;
  }

  function computeIndents(lines, lang, opts) {
    if (isC(lang)) return computeIndentsC(lines, opts);
    opts = opts || {};
    var unit = opts.unit || 4;
    var preserve = opts.preserve !== false;
    lang = (lang || "verilog").toLowerCase() === "vhdl" ? "vhdl" : "verilog";

    var stack = [];          // {type, open, content, ifs}
    var rootIfs = [];        // one-line-indent level of each pending Verilog "if" (for "else")
    var ctl = 0;             // pending one-line indents (Verilog if/else/always without begin)
    var cont = false;        // the next line continues an unfinished statement
    var stmt = null;         // {orig, now}: first line of the current unfinished statement
    var st = { inBlock: false };
    var out = [];

    function top() { return stack.length ? stack[stack.length - 1] : null; }
    function ifs() { var t = top(); return t && t.ifs ? t.ifs : rootIfs; }
    function base() { var t = top(); return t ? t.content : 0; }
    function popType(pred) {
      for (var k = stack.length - 1; k >= 0; k--) {
        if (pred(stack[k])) { var f = stack[k]; stack.length = k; return f; }
      }
      return null;
    }

    for (var n = 0; n < lines.length; n++) {
      var raw = lines[n];
      var wasBlock = st.inBlock;
      var code = codeOf(raw, lang, st).trim();
      var text = raw.trim();
      if (wasBlock) { out.push(leading(raw)); continue; }   // inside /* ... */: untouched
      if (!text) { out.push(0); continue; }
      if (!code) {                                            // comment-only line
        out.push(cont && stmt ? stmt.now + unit : base() + ctl * unit);
        continue;
      }
      var lc = lang === "vhdl" ? code.toLowerCase() : code;
      var body = lc;
      var indent;
      var frameOp = false;
      var t;

      // ---- 1. where does this line start?
      if (lang === "verilog") {
        var lead = body.match(V_CLOSE);
        if (lead && !cont) {
          var f = popType(function (x) { return x.type !== "("; }) || null;
          indent = f ? f.open : 0;
          frameOp = true;
          body = body.slice(lead[0].length).trim();
          ctl = 0;
        } else if (/^\)/.test(body)) {
          var fp = popType(function (x) { return x.type === "("; });
          indent = fp ? fp.open : base();
          body = body.slice(1);
          frameOp = true;
        } else if (cont && stmt) {
          indent = stmt.now + unit;
          if (preserve && leading(raw) - stmt.orig > 0) indent = stmt.now + (leading(raw) - stmt.orig);
        } else {
          var pend = ifs();
          if (/^else\b/.test(body) && pend.length) ctl = pend.pop();   // pair with its "if"
          else if (ctl === 0) pend.length = 0;                           // earlier ifs are finished
          indent = base() + (/^begin\b/.test(body) ? Math.max(ctl - 1, 0) * unit : ctl * unit);
          if (/^(else\s+)?if\b/.test(body)) pend.push(ctl);
        }
      } else {
        body = body.replace(/^[a-z_]\w*\s*:(?!=)\s*/, function (lab) {
          return /^(when|others)\b/.test(lab) ? lab : "";
        });
        t = top();
        if (/^end\b/.test(body) && !cont) {
          var fh = popType(function (x) { return x.type !== "("; });
          indent = fh ? fh.open : 0;
          frameOp = true;
          body = body.replace(/^end\b[^;]*/, "");
        } else if (/^\)/.test(body)) {
          var fq = popType(function (x) { return x.type === "("; });
          indent = fq ? fq.open : base();
          body = body.slice(1);
          frameOp = true;
        } else if (!cont && t && t.type === "if" && /^(elsif|else)\b/.test(body)) {
          indent = t.open; frameOp = true;
        } else if (!cont && t && t.type === "case" && /^when\b/.test(body)) {
          indent = t.open + unit; frameOp = true;
        } else if (!cont && t && H_BEGIN_OWNERS[t.type] && /^begin\b/.test(body)) {
          indent = t.open; frameOp = true; body = body.slice(5);
        } else if (cont && stmt) {
          indent = stmt.now + unit;
          if (preserve && leading(raw) - stmt.orig > 0) indent = stmt.now + (leading(raw) - stmt.orig);
        } else {
          indent = base();
        }
      }
      out.push(Math.max(indent, 0));

      // ---- 2. what does this line open or close?
      var pushed = false;
      if (lang === "verilog") {
        var w = body.match(/^\s*(\w+)/);
        var kw = w ? w[1] : "";
        if (V_OPEN[kw]) {
          stack.push({ type: kw, open: indent, content: indent + unit, ifs: [] });
          pushed = true;
        }
        var nb = count(/\bbegin\b/g, body) + count(/\bfork\b/g, body) * (kw === "fork" ? 0 : 1);
        var ne = count(/\bend\b/g, body) + count(/\bjoin\w*\b/g, body);
        for (; nb > 0 && ne > 0; nb--, ne--) {}
        for (; ne > 0; ne--) popType(function (x) { return x.type !== "("; });
        for (; nb > 0; nb--) { stack.push({ type: "begin", open: indent, content: indent + unit, ifs: [] }); pushed = true; }
      } else {
        var isEnd = /^end\b/.test(lc.replace(/^[a-z_]\w*\s*:(?!=)\s*/, ""));
        if (!isEnd) {
          var b = body.trim();
          var type = null;
          if (/^(for|if)\b.*\bgenerate\b/.test(b)) type = "generate";
          else if (/^if\b/.test(b)) type = "if";
          else if (/^case\b/.test(b)) type = "case";
          else if (/^((for|while)\b.*)?\bloop\b/.test(b)) type = "loop";
          else if (/^(postponed\s+)?process\b/.test(b)) type = "process";
          else if (/^entity\s+\w+\s+is\b/.test(b)) type = "entity";
          else if (/^architecture\b.*\bis\b/.test(b)) type = "architecture";
          else if (/^package\b.*\bis\b/.test(b)) type = "package";
          else if (/^(component|block)\b/.test(b) && !/\b(port|generic)\s+map\b/.test(b) &&
                   !/;\s*$/.test(b)) type = b.split(/\s/)[0];
          else if (/^((pure|impure)\s+)?(function|procedure)\b/.test(b) && !/;\s*$/.test(b))
            type = /function/.test(b) ? "function" : "procedure";
          else if (/\b(record|protected)\s*$/.test(b)) type = "record";
          if (type) {
            var content = indent + (type === "case" ? 2 * unit : unit);
            stack.push({ type: type, open: indent, content: content });
            pushed = true;
          }
        }
      }
      // parentheses: net opens push a frame, net closes pop
      var depth = count(/\(/g, body) - count(/\)/g, body);
      for (; depth < 0; depth++) popType(function (x) { return x.type === "("; });
      for (; depth > 0; depth--) { stack.push({ type: "(", open: indent, content: indent + unit }); pushed = true; }

      // ---- 3. is the statement finished?
      var tail = lc.trim();
      var inParen = top() && top().type === "(";
      var done;
      if (lang === "verilog") {
        done = V_DONE.test(tail) || /^`/.test(tail) || /^\(\*/.test(tail);
        // case labels ("2'b01:", "default:") indent the statement on the next line
        var label = /^[^=?<>]*[^:]:$/.test(tail);
        var control = V_CONTROL.test(body.trim()) || label;
        if (pushed) { ctl = 0; cont = false; stmt = null; }
        else if (done) { ctl = 0; cont = false; stmt = null; }
        else if (control && !cont) { ctl += 1; }
        else if (!inParen) {
          if (!cont) stmt = { orig: leading(raw), now: indent };
          cont = true;
        }
      } else {
        done = /;$/.test(tail) || /\b(then|is|begin|loop|generate|record)$/.test(tail) ||
               /=>$/.test(tail) && frameOp;
        if (pushed || frameOp || done || inParen) { cont = false; stmt = null; }
        else {
          if (!cont) stmt = { orig: leading(raw), now: indent };
          cont = true;
        }
      }
    }

    var next;
    if (cont && stmt) next = stmt.now + unit;
    else next = base() + ctl * unit;
    return { indents: out, next: next };
  }


  /* ---------------------------------------------------------------- C / C++ (Vivado HLS) */
  var C_CONTROL = /^(\}\s*)?(if|for|while|else(\s+if)?|do)\b/;

  function computeIndentsC(lines, opts) {
    opts = opts || {};
    var unit = opts.unit || 4;
    var preserve = opts.preserve !== false;
    var stack = [];          // {kind: "{", content, sw} | {kind: "(", col}
    var pending = 0;         // bodies of if/for/while/else without braces
    var ifs = [];            // indentation of open "if" headers (for a following "else")
    var header = false;      // a control header whose parentheses are still open
    var swNext = false;      // the next "{" opens a switch body
    var stmt = null;         // first line of a statement spanning several lines
    var stmtStart = 0;       // its indentation (a "{" opens one level deeper than this)
    var st = { inBlock: false };
    var out = [];

    function top() { return stack.length ? stack[stack.length - 1] : null; }
    function base() {
      for (var k = stack.length - 1; k >= 0; k--) if (stack[k].kind === "{") return stack[k].content;
      return 0;
    }
    function inParen() { var t = top(); return t && t.kind === "("; }

    for (var i = 0; i < lines.length; i++) {
      var raw = lines[i];
      var wasBlock = st.inBlock;
      var code = codeOf(raw, "verilog", st).replace(/'(\\.|[^'\\])'/g, "''").trim();
      if (wasBlock) { out.push(leading(raw)); continue; }
      if (!code) {
        out.push(inParen() ? top().col : base() + pending * unit);
        continue;
      }
      if (code[0] === "#") { out.push(0); continue; }   // preprocessor / #pragma HLS at column 0
      var ind;
      if (inParen()) {
        var p = top();
        ind = preserve && stmt ? stmt.now + (leading(raw) - stmt.orig) : (code[0] === ")" ? p.col - 1 : p.col);
      } else {
        var lvl = base();
        if (code[0] === "}") {
          ind = Math.max(0, lvl - unit);
          pending = 0;
        } else if (/^(case\b|default\s*:)/.test(code) && top() && top().sw) {
          ind = Math.max(0, lvl - unit);
          pending = 0;
        } else if (/^else\b/.test(code)) {
          ind = ifs.length ? ifs.pop() : lvl + pending * unit;
          pending = Math.max(0, (ind - lvl) / unit);
        } else if (code[0] === "{") {
          ind = lvl + Math.max(0, pending - 1) * unit;
        } else {
          ind = lvl + pending * unit;
        }
        stmt = { orig: leading(raw), now: ind };
        stmtStart = ind;
      }
      out.push(ind);

      var inParenAtStart = inParen();
      var isHeader = !inParen() && C_CONTROL.test(code);
      if (isHeader && /^(\}\s*)?if\b/.test(code)) ifs.push(ind);
      if (!inParen() && /^switch\b/.test(code)) swNext = true;
      var pendBefore = pending;
      for (var j = 0; j < code.length; j++) {
        var ch = code[j];
        if (ch === "{") {
          stack.push({ kind: "{", content: (inParenAtStart ? stmtStart : ind) + unit, sw: swNext });
          swNext = false;
          pending = 0;
          header = false;
        } else if (ch === "}") {
          while (stack.length && top().kind !== "{") stack.pop();
          stack.pop();
          pending = 0;
          if (j === 0 && !/^\}\s*else\b/.test(code)) ifs = ifs.filter(function (x) { return x < base(); });
        } else if (ch === "(") {
          stack.push({ kind: "(", col: ind + j + 1 });
        } else if (ch === ")") {
          if (inParen()) stack.pop();
        } else if (ch === ";" && !inParen()) {
          pending = 0;
          header = false;
        }
      }
      if (isHeader) header = true;
      if (header && !inParen()) {
        var last = code[code.length - 1];
        if (last !== "{" && last !== ";" && last !== "}") pending = pendBefore + 1;
        header = false;
      }
    }
    var next;
    if (inParen()) next = top().col;
    else next = base() + pending * unit;
    return { indents: out, next: next };
  }

  function isC(lang) { return /^(cpp|c|c_cpp|hls)$/i.test(lang || ""); }

  /* Re-indent a whole document.  Returns the new text. */
  function formatCode(text, lang, opts) {
    var lines = text.split("\n");
    var r = computeIndents(lines, lang, opts);
    var st = { inBlock: false };
    return lines.map(function (l, i) {
      var wasBlock = st.inBlock;
      codeOf(l, lang === "vhdl" ? "vhdl" : "verilog", st);
      if (wasBlock) return l;
      var t = l.replace(/^[ \t]+/, "").replace(/[ \t]+$/, "");
      return t ? new Array(r.indents[i] + 1).join(" ") + t : "";
    }).join("\n");
  }

  var api = { computeIndents: computeIndents, formatCode: formatCode, leading: leading };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HDLIndent = api;
})(this);
