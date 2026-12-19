"""Pace source reader, scope checker and reference interpreter."""

import ast
from dataclasses import dataclass, field
import keyword
import operator
import re

MASK = (1 << 64) - 1
NAME = r"[A-Za-z_][A-Za-z_0-9]*"
RESERVED = set("let be set to input for each in if then else while do end function return print write and or not".split())
BINARY = {
    ast.Add: ("+", operator.add), ast.Sub: ("-", operator.sub),
    ast.Mult: ("*", operator.mul), ast.FloorDiv: ("/", operator.floordiv),
    ast.Mod: ("%", operator.mod), ast.BitAnd: ("&", operator.and_),
    ast.BitOr: ("|", operator.or_), ast.BitXor: ("^", operator.xor),
    ast.LShift: ("<<", operator.lshift), ast.RShift: (">>", operator.rshift),
    ast.Eq: ("==", operator.eq), ast.NotEq: ("!=", operator.ne),
    ast.Lt: ("<", operator.lt), ast.LtE: ("<=", operator.le),
    ast.Gt: (">", operator.gt), ast.GtE: (">=", operator.ge),
}
UNARY = {ast.Not: ("!", operator.not_), ast.Invert: ("~", operator.invert), ast.USub: ("-", operator.neg)}


class PaceError(ValueError):
    pass


@dataclass
class Statement:
    line: int
    kind: str
    name: str = ""
    expr: ast.expr | None = None
    body: list = field(default_factory=list)
    other: list = field(default_factory=list)


@dataclass
class Program:
    functions: dict
    body: list


def valid_name(name):
    return re.fullmatch(NAME, name) and name not in RESERVED and not keyword.iskeyword(name)


def expression(text, line):
    try:
        return ast.parse(text.strip(), mode="eval").body
    except SyntaxError as exc:
        raise PaceError(f"line {line}: invalid expression {text!r}") from exc


def parse(source):
    program = Program({}, [])
    current = program.body
    stack = []
    for number, raw in enumerate(source.splitlines(), 1):
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        if text == "end":
            if not stack:
                raise PaceError(f"line {number}: unmatched end")
            current, _ = stack.pop()
            continue
        if text == "else":
            if not stack or stack[-1][1].kind != "if" or current is stack[-1][1].other:
                raise PaceError(f"line {number}: unmatched else")
            current = stack[-1][1].other
            continue
        if match := re.fullmatch(rf"function ({NAME})\((.*)\)", text):
            name, params = match.groups()
            args = [part.strip() for part in params.split(",")] if params.strip() else []
            if stack or not valid_name(name) or name in program.functions:
                raise PaceError(f"line {number}: invalid or duplicate function {name}")
            if len(set(args)) != len(args) or not all(map(valid_name, args)):
                raise PaceError(f"line {number}: invalid parameters")
            stmt = Statement(number, "function", name)
            program.functions[name] = (args, stmt)
        elif match := re.fullmatch(rf"(?:let ({NAME}) be|set ({NAME}) to) (.+)", text):
            new, existing, value = match.groups()
            stmt = Statement(number, "let" if new else "set", new or existing, expression(value, number))
        elif match := re.fullmatch(r"if (.+) then", text):
            stmt = Statement(number, "if", expr=expression(match[1], number))
        elif match := re.fullmatch(r"while (.+) do", text):
            stmt = Statement(number, "while", expr=expression(match[1], number))
        elif match := re.fullmatch(rf"for each ({NAME}) in input", text):
            stmt = Statement(number, "each", match[1])
        elif match := re.fullmatch(r"(print|write|return) (.+)", text):
            stmt = Statement(number, match[1], expr=expression(match[2], number))
        else:
            raise PaceError(f"line {number}: unknown instruction {text!r}")
        if stmt.kind != "function":
            current.append(stmt)
        if stmt.kind in ("function", "each", "if", "while"):
            stack.append((current, stmt))
            current = stmt.body
    if stack:
        raise PaceError(f"line {stack[-1][1].line}: missing end")
    for args, function in program.functions.values():
        check_block(program, function.body, set(args), True)
        if not function.body or function.body[-1].kind != "return":
            raise PaceError(f"line {function.line}: finish function with a return")
    check_block(program, program.body, set(), False)
    return program


def check_expr(node, names, functions):
    if isinstance(node, ast.Constant) and type(node.value) is int and 0 <= node.value <= MASK:
        return
    if isinstance(node, ast.Name):
        if node.id not in names:
            raise PaceError(f"unknown variable {node.id}")
        return
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY:
        children = [node.left, node.right]
    elif isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in BINARY:
        children = [node.left, node.comparators[0]]
    elif isinstance(node, ast.UnaryOp) and type(node.op) in UNARY:
        children = [node.operand]
    elif isinstance(node, ast.BoolOp):
        children = node.values
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name = node.func.id
        if name not in functions:
            raise PaceError(f"unknown function {name}")
        if node.keywords or len(node.args) != len(functions[name][0]):
            raise PaceError(f"wrong arguments to {name}")
        children = node.args
    else:
        raise PaceError("expected an unsigned integer expression")
    for child in children:
        check_expr(child, names, functions)


def check_block(program, block, names, inside_function, readonly=frozenset()):
    for stmt in block:
        kind = stmt.kind
        if stmt.expr is not None:
            try:
                if kind == "print" and isinstance(stmt.expr, ast.Constant) and isinstance(stmt.expr.value, str):
                    stmt.expr.value.encode("utf-8")
                else:
                    check_expr(stmt.expr, names, program.functions)
            except (ValueError, UnicodeError) as exc:
                raise PaceError(f"line {stmt.line}: {exc}") from exc
        if inside_function and kind in ("each", "print", "write"):
            raise PaceError(f"line {stmt.line}: input and output belong in the main program")
        if kind == "return" and not inside_function:
            raise PaceError(f"line {stmt.line}: return outside function")
        if kind in ("let", "each") and (not valid_name(stmt.name) or stmt.name in names):
            raise PaceError(f"line {stmt.line}: invalid or duplicate name {stmt.name}")
        if kind == "let":
            names.add(stmt.name)
        elif kind == "set" and (stmt.name not in names or stmt.name in readonly):
            raise PaceError(f"line {stmt.line}: cannot assign to {stmt.name}")
        elif kind == "each":
            check_block(program, stmt.body, names | {stmt.name}, False, readonly | {stmt.name})
        elif kind in ("if", "while"):
            check_block(program, stmt.body, names.copy(), inside_function, readonly)
            check_block(program, stmt.other, names.copy(), inside_function, readonly)


class Interpreter:
    def __init__(self, program, data=b"", limit=None):
        self.program = program
        self.data = data
        self.output = bytearray()
        self.limit = limit

    def evaluate(self, node, env):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return env[node.id]
        if isinstance(node, ast.Call):
            params, function = self.program.functions[node.func.id]
            args = [self.evaluate(value, env) for value in node.args]
            return self.execute(function.body, dict(zip(params, args)))
        if isinstance(node, ast.BoolOp):
            combine = all if isinstance(node.op, ast.And) else any
            return int(combine(self.evaluate(child, env) for child in node.values))
        if isinstance(node, ast.UnaryOp):
            return UNARY[type(node.op)][1](self.evaluate(node.operand, env)) & MASK
        if isinstance(node, ast.Compare):
            op, right = type(node.ops[0]), node.comparators[0]
        else:
            op, right = type(node.op), node.right
        left = self.evaluate(node.left, env)
        right = self.evaluate(right, env)
        if op in (ast.LShift, ast.RShift):
            right &= 63
        if op in (ast.FloorDiv, ast.Mod) and not right:
            raise PaceError("division by zero")
        return BINARY[op][1](left, right) & MASK

    def execute(self, block, env):
        for stmt in block:
            if self.limit is not None:
                self.limit -= 1
                if self.limit < 0:
                    raise PaceError("compile-time evaluation budget reached")
            if stmt.kind == "while":
                while self.evaluate(stmt.expr, env):
                    if self.limit is not None and not stmt.body:
                        raise PaceError("empty loop during compile-time evaluation")
                    result = self.execute(stmt.body, env)
                    if result is not None:
                        return result
                continue
            if stmt.kind == "each":
                for byte in self.data:
                    env[stmt.name] = byte
                    self.execute(stmt.body, env)
                continue
            value = self.evaluate(stmt.expr, env)
            if stmt.kind in ("set", "let"):
                env[stmt.name] = value
            elif stmt.kind == "if":
                result = self.execute(stmt.body if value else stmt.other, env)
                if result is not None:
                    return result
            elif stmt.kind == "return":
                return value
            elif stmt.kind == "write":
                self.output.append(value & 255)
            elif stmt.kind == "print":
                self.output.extend((str(value) + "\n").encode("utf-8"))

    def run(self):
        self.execute(self.program.body, {})
        return bytes(self.output)
