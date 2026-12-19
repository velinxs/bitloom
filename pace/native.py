"""Lower checked Pace programs to C with optional byte-function specialization."""

import ast
from .language import BINARY, UNARY, Interpreter, PaceError

PRELUDE = r"""
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <inttypes.h>

static uint64_t divisor(uint64_t value) {
    if (value == 0) {
        fputs("division by zero\n", stderr);
        exit(1);
    }
    return value;
}

static unsigned char *read_data(size_t *length) {
    size_t capacity = 65536;
    unsigned char *data = malloc(capacity);
    if (!data) exit(1);
    for (;;) {
        size_t received = fread(data + *length, 1, capacity - *length, stdin);
        *length += received;
        if (ferror(stdin)) exit(1);
        if (feof(stdin)) return data;
        if (*length == capacity) {
            if (capacity > SIZE_MAX / 2) exit(1);
            capacity *= 2;
            data = realloc(data, capacity);
            if (!data) exit(1);
        }
    }
}
"""


def lookup_table(program, name):
    # Input and output statements are disallowed in functions. If an argument
    # fails or costs too much to evaluate, leave the original call in place.
    interpreter = Interpreter(program, limit=50_000)
    params, function = program.functions[name]
    try:
        return [interpreter.execute(function.body, {params[0]: value}) for value in range(256)]
    except (PaceError, RecursionError):
        return None


class Generator:
    def __init__(self, program, use_tables):
        self.program = program
        self.use_tables = use_tables
        self.tables = {}
        self.byte_names = set()
        self.needs_input = False

    def expression(self, node):
        if isinstance(node, ast.Constant):
            return f"UINT64_C({node.value})"
        if isinstance(node, ast.Name):
            return f"v_{node.id}"
        if isinstance(node, ast.Call):
            name = node.func.id
            args = [self.expression(arg) for arg in node.args]
            if (self.use_tables and len(args) == 1 and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in self.byte_names):
                if name not in self.tables:
                    self.tables[name] = lookup_table(self.program, name)
                if self.tables[name] is not None:
                    return f"((uint64_t)table_{name}[{args[0]}])"
            return f"f_{name}({', '.join(args)})"
        if isinstance(node, ast.UnaryOp):
            op = UNARY[type(node.op)][0]
            return f"((uint64_t)({op}{self.expression(node.operand)}))"
        if isinstance(node, ast.BoolOp):
            op = " && " if isinstance(node.op, ast.And) else " || "
            return "((uint64_t)(" + op.join(map(self.expression, node.values)) + "))"
        left = self.expression(node.left)
        if isinstance(node, ast.Compare):
            op = BINARY[type(node.ops[0])][0]
            return f"((uint64_t)({left} {op} {self.expression(node.comparators[0])}))"
        op = BINARY[type(node.op)][0]
        right = self.expression(node.right)
        if op in ("<<", ">>"):
            right = f"({right} & 63)"
        if op in ("/", "%"):
            right = f"divisor({right})"
        return f"({left} {op} {right})"

    def block(self, statements, indent="    "):
        lines = []
        for stmt in statements:
            kind = stmt.kind
            if kind == "print" and isinstance(stmt.expr, ast.Constant) and isinstance(stmt.expr.value, str):
                data = (stmt.expr.value + "\n").encode()
                octets = "".join(f"\\{byte:03o}" for byte in data)
                lines.append(f'{indent}fwrite("{octets}", 1, {len(data)}, stdout);')
                continue
            value = self.expression(stmt.expr) if stmt.expr is not None else None
            if kind in ("let", "set"):
                declaration = "uint64_t " if kind == "let" else ""
                lines.append(f"{indent}{declaration}v_{stmt.name} = {value};")
            elif kind == "return":
                lines.append(f"{indent}return {value};")
            elif kind == "print":
                lines.append(f'{indent}printf("%" PRIu64 "\\n", (uint64_t)({value}));')
            elif kind == "write":
                lines.append(f"{indent}putchar((unsigned char)({value}));")
            elif kind == "each":
                self.needs_input = True
                index = f"i_{stmt.line}"
                lines.append(f"{indent}for (size_t {index}=0; {index}<length; ++{index}) {{")
                lines.append(f"{indent}    uint64_t v_{stmt.name} = data[{index}];")
                self.byte_names.add(stmt.name)
                lines.extend(self.block(stmt.body, indent + "    "))
                self.byte_names.remove(stmt.name)
                lines.append(indent + "}")
            else:
                lines.append(f"{indent}{kind} ({value}) {{")
                lines.extend(self.block(stmt.body, indent + "    "))
                if stmt.other:
                    lines.append(indent + "} else {")
                    lines.extend(self.block(stmt.other, indent + "    "))
                lines.append(indent + "}")
        return lines

    def generate(self):
        declarations = []
        definitions = []
        for name, (params, function) in self.program.functions.items():
            args = ", ".join(f"uint64_t v_{arg}" for arg in params) or "void"
            signature = f"static uint64_t f_{name}({args})"
            declarations.append(signature + ";")
            definitions.extend([signature + " {", *self.block(function.body), "}"])
        main = self.block(self.program.body)
        for name, values in self.tables.items():
            if values is not None:
                width = next(w for w in (8, 16, 32, 64) if max(values) < 1 << w)
                data = ", ".join(f"UINT64_C({value})" for value in values)
                declarations.append(f"static const uint{width}_t table_{name}[256] = {{{data}}};")
        if self.needs_input:
            main = ["    size_t length = 0;", "    unsigned char *data = read_data(&length);",
                    *main, "    free(data);"]
        return "\n".join([PRELUDE, *declarations, *definitions, "int main(void) {",
                          *main, "    return fflush(stdout) || ferror(stdout);", "}", ""])
