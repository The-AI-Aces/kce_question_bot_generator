"""
Builds runnable Java/C++ test-runner code around a student's submitted function,
by inferring types (int, bool, string, int[], string[]) from the JSON test case values
and dynamically inspecting the student's actual method signature to ensure exact argument parity.

Features:
- Dynamically parses Java and C++ method signatures from student code.
- Automatically handles signature mismatches (e.g. test input has redundant 'n' but method takes only 'arr', or vice-versa).
- Auto-wraps student code in class Solution if omitted.
- Supports void in-place methods (e.g. array rotation, in-place sorting).
- Produces clean JSON-compatible stdout marked with __EVAL_RESULT__: for precise grading.
"""

import re
import json


def infer_category(value):
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "int"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (list, tuple)):
        if not value:
            return "int_list"
        if all(isinstance(v, bool) for v in value):
            return "bool_list"
        if all(isinstance(v, int) for v in value):
            return "int_list"
        if all(isinstance(v, str) for v in value):
            return "string_list"
        return "int_list"
    if value is None:
        return "int"
    return "int"


# ---------------- JAVA ----------------

JAVA_TYPE = {
    "bool": "boolean",
    "int": "int",
    "string": "String",
    "bool_list": "boolean[]",
    "int_list": "int[]",
    "string_list": "String[]",
}


def java_literal(category, value):
    if value is None:
        return "null"
    if category == "bool":
        return "true" if value else "false"
    if category == "int":
        return str(int(value) if isinstance(value, (int, float)) else value)
    if category == "string":
        return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'
    if category == "int_list":
        if not isinstance(value, (list, tuple)):
            return "new int[]{}"
        return "new int[]{" + ",".join(str(int(v) if isinstance(v, (int, float)) else v) for v in value) + "}"
    if category == "bool_list":
        if not isinstance(value, (list, tuple)):
            return "new boolean[]{}"
        return "new boolean[]{" + ",".join("true" if v else "false" for v in value) + "}"
    if category == "string_list":
        if not isinstance(value, (list, tuple)):
            return "new String[]{}"
        return "new String[]{" + ",".join('"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"' for v in value) + "}"
    return str(value)


def parse_java_method(code: str, function_name: str):
    """
    Extracts return type, parameter list, and whether 'class Solution' is present in student Java code.
    Returns: (ret_type, params, has_class)
    """
    has_class = bool(re.search(r'\bclass\s+Solution\b', code))
    pattern = rf'(?:(?:public|private|protected|static|final|synchronized)\s+)*([\w<>\[\]]+)\s+{re.escape(function_name)}\s*\(([^)]*)\)'
    match = re.search(pattern, code)
    if not match:
        return None, None, has_class

    ret_type = match.group(1).strip()
    raw_params = match.group(2).strip()

    params = []
    if raw_params:
        for p in raw_params.split(','):
            p = p.strip()
            if not p:
                continue
            parts = p.split()
            if len(parts) >= 2:
                p_type = " ".join(parts[:-1]).strip()
                p_name = parts[-1].strip()
                while p_name.endswith("[]"):
                    p_type += "[]"
                    p_name = p_name[:-2].strip()

                cat = "int"
                if p_type in ("int", "long", "short", "byte"):
                    cat = "int"
                elif p_type in ("boolean", "Boolean"):
                    cat = "bool"
                elif p_type in ("String", "char", "Character"):
                    cat = "string"
                elif "[]" in p_type or "List" in p_type:
                    if "String" in p_type:
                        cat = "string_list"
                    elif "bool" in p_type.lower():
                        cat = "bool_list"
                    else:
                        cat = "int_list"

                params.append({
                    "raw_type": p_type,
                    "name": p_name,
                    "category": cat
                })

    return ret_type, params, has_class


def build_java_harness(student_code, function_name, test_input, expected_output=None):
    if isinstance(test_input, dict):
        input_dict = dict(test_input)
    elif isinstance(test_input, (list, tuple)):
        input_dict = {f"arg{i}": v for i, v in enumerate(test_input)}
    else:
        input_dict = {"arg0": test_input}

    ret_type, formal_params, has_class = parse_java_method(student_code, function_name)

    decls = []
    call_args_list = []
    first_array_name = None

    if formal_params is not None:
        input_keys = list(input_dict.keys())

        for i, p in enumerate(formal_params):
            p_name = p["name"]
            p_cat = p["category"]
            p_type = JAVA_TYPE.get(p_cat, p["raw_type"])

            # 1. Exact name match
            if p_name in input_dict:
                val = input_dict[p_name]
            # 2. Common aliases
            elif p_name in ("arr", "nums", "numbers", "array") and any(k in input_dict for k in ("arr", "nums", "numbers", "array")):
                matched_k = next(k for k in ("arr", "nums", "numbers", "array") if k in input_dict)
                val = input_dict[matched_k]
            elif p_name in ("target", "k", "val") and any(k in input_dict for k in ("target", "k", "val")):
                matched_k = next(k for k in ("target", "k", "val") if k in input_dict)
                val = input_dict[matched_k]
            elif p_name in ("s", "str", "string") and any(k in input_dict for k in ("s", "str", "string")):
                matched_k = next(k for k in ("s", "str", "string") if k in input_dict)
                val = input_dict[matched_k]
            # 3. Positional match
            elif i < len(input_keys):
                val = input_dict[input_keys[i]]
            # 4. Deduced length parameter (e.g. n) if test_input didn't supply it
            elif p_cat == "int" and p_name.lower() in ("n", "size", "length", "len") and first_array_name is not None:
                decls.append(f"int {p_name} = {first_array_name}.length;")
                call_args_list.append(p_name)
                continue
            else:
                val = 0 if p_cat == "int" else (False if p_cat == "bool" else "")

            if p_cat in ("int_list", "bool_list", "string_list") and first_array_name is None:
                first_array_name = p_name

            decls.append(f"{p_type} {p_name} = {java_literal(p_cat, val)};")
            call_args_list.append(p_name)
    else:
        # Fallback to test_input keys
        for name, val in input_dict.items():
            cat = infer_category(val)
            if cat in ("int_list", "bool_list", "string_list") and first_array_name is None:
                first_array_name = name
            decls.append(f"{JAVA_TYPE[cat]} {name} = {java_literal(cat, val)};")
            call_args_list.append(name)

    call_args = ", ".join(call_args_list)

    if expected_output is not None:
        try:
            out_cat = infer_category(expected_output)
        except Exception:
            out_cat = "int"
    elif ret_type:
        if "[]" in ret_type or "List" in ret_type:
            out_cat = "int_list"
        elif "bool" in ret_type.lower():
            out_cat = "bool"
        elif "string" in ret_type.lower():
            out_cat = "string"
        else:
            out_cat = "int"
    else:
        out_cat = "int"

    if out_cat in ("bool", "int"):
        print_stmt = "System.out.println(result);"
    elif out_cat == "string":
        print_stmt = 'System.out.println(result == null ? "null" : ("\\"" + result + "\\""));'
    elif out_cat == "int_list":
        print_stmt = "System.out.println(joinIntArray(result));"
    elif out_cat == "bool_list":
        print_stmt = "System.out.println(joinBoolArray(result));"
    elif out_cat == "string_list":
        print_stmt = "System.out.println(joinStringArray(result));"
    else:
        print_stmt = "System.out.println(result);"

    helpers = r"""
    static String joinIntArray(int[] arr) {
        if (arr == null) return "null";
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) { sb.append(arr[i]); if (i < arr.length - 1) sb.append(","); }
        sb.append("]"); return sb.toString();
    }
    static String joinBoolArray(boolean[] arr) {
        if (arr == null) return "null";
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) { sb.append(arr[i]); if (i < arr.length - 1) sb.append(","); }
        sb.append("]"); return sb.toString();
    }
    static String joinStringArray(String[] arr) {
        if (arr == null) return "null";
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) {
            sb.append("\"");
            if (arr[i] != null) sb.append(arr[i].replace("\"", "\\\""));
            sb.append("\"");
            if (i < arr.length - 1) sb.append(",");
        }
        sb.append("]"); return sb.toString();
    }
"""

    if not has_class:
        imports = "\n".join([l for l in student_code.splitlines() if l.strip().startswith("import ")])
        body = "\n".join([l for l in student_code.splitlines() if not l.strip().startswith("import ")])
        class_code = f"{imports}\nimport java.util.*;\n\nclass Solution {{\n{body}\n}}"
    else:
        class_code = "import java.util.*;\n" + student_code

    if ret_type == "void":
        print_call = f"System.out.println(joinIntArray({first_array_name}));" if first_array_name else 'System.out.println("null");'
        exec_block = f"""
        sol.{function_name}({call_args});
        System.out.print("__EVAL_RESULT__:");
        {print_call}
"""
    else:
        exec_block = f"""
        var result = sol.{function_name}({call_args});
        System.out.print("__EVAL_RESULT__:");
        {print_stmt}
"""

    harness = class_code + "\n\n"
    harness += "public class Main {\n"
    harness += helpers
    harness += "    public static void main(String[] args) throws Exception {\n"
    harness += "        Solution sol = new Solution();\n"
    for d in decls:
        harness += "        " + d + "\n"
    harness += exec_block
    harness += "    }\n"
    harness += "}\n"
    return harness


# ---------------- C++ ----------------

CPP_TYPE = {
    "bool": "bool",
    "int": "int",
    "string": "string",
    "bool_list": "vector<bool>",
    "int_list": "vector<int>",
    "string_list": "vector<string>",
}


def cpp_literal(category, value):
    if category == "bool":
        return "true" if value else "false"
    if category == "int":
        return str(int(value) if isinstance(value, (int, float)) else value)
    if category == "string":
        return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'
    if category == "int_list":
        if not isinstance(value, (list, tuple)):
            return "{}"
        return "{" + ",".join(str(int(v) if isinstance(v, (int, float)) else v) for v in value) + "}"
    if category == "bool_list":
        if not isinstance(value, (list, tuple)):
            return "{}"
        return "{" + ",".join("true" if v else "false" for v in value) + "}"
    if category == "string_list":
        if not isinstance(value, (list, tuple)):
            return "{}"
        return "{" + ",".join('"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"' for v in value) + "}"
    return str(value)


def parse_cpp_method(code: str, function_name: str):
    """
    Extracts return type, parameter list, and whether 'class Solution' is present in student C++ code.
    Returns: (ret_type, params, has_class)
    """
    has_class = bool(re.search(r'\bclass\s+Solution\b', code))
    pattern = rf'(?:(?:inline|static|virtual)\s+)*([\w:<>]+(?:\s*[*&])?)\s+{re.escape(function_name)}\s*\(([^)]*)\)'
    match = re.search(pattern, code)
    if not match:
        return None, None, has_class

    ret_type = match.group(1).strip()
    raw_params = match.group(2).strip()

    params = []
    if raw_params:
        for p in raw_params.split(','):
            p = p.strip()
            if not p:
                continue
            p_clean = re.sub(r'\bconst\s+', '', p).strip()
            m_param = re.search(r'([\w:<>]+(?:\s*[*&])?)\s+([a-zA-Z_]\w*)', p_clean)
            if m_param:
                p_type = m_param.group(1).strip()
                p_name = m_param.group(2).strip()
            else:
                parts = p_clean.split()
                p_type = " ".join(parts[:-1]).strip()
                p_name = parts[-1].strip()

            cat = "int"
            if "vector" in p_type or "list" in p_type.lower():
                if "string" in p_type.lower():
                    cat = "string_list"
                elif "bool" in p_type.lower():
                    cat = "bool_list"
                else:
                    cat = "int_list"
            elif "bool" in p_type.lower():
                cat = "bool"
            elif "string" in p_type.lower():
                cat = "string"
            elif "int" in p_type or "long" in p_type or "short" in p_type:
                cat = "int"

            params.append({
                "raw_type": p_type,
                "name": p_name,
                "category": cat
            })

    return ret_type, params, has_class


def build_cpp_harness(student_code, function_name, test_input, expected_output=None):
    if isinstance(test_input, dict):
        input_dict = dict(test_input)
    elif isinstance(test_input, (list, tuple)):
        input_dict = {f"arg{i}": v for i, v in enumerate(test_input)}
    else:
        input_dict = {"arg0": test_input}

    ret_type, formal_params, has_class = parse_cpp_method(student_code, function_name)

    decls = []
    call_args_list = []
    first_vec_name = None

    if formal_params is not None:
        input_keys = list(input_dict.keys())

        for i, p in enumerate(formal_params):
            p_name = p["name"]
            p_cat = p["category"]
            p_type = CPP_TYPE.get(p_cat, p["raw_type"].replace('&', '').strip())

            # 1. Exact name match
            if p_name in input_dict:
                val = input_dict[p_name]
            # 2. Common aliases
            elif p_name in ("arr", "nums", "numbers", "array") and any(k in input_dict for k in ("arr", "nums", "numbers", "array")):
                matched_k = next(k for k in ("arr", "nums", "numbers", "array") if k in input_dict)
                val = input_dict[matched_k]
            elif p_name in ("target", "k", "val") and any(k in input_dict for k in ("target", "k", "val")):
                matched_k = next(k for k in ("target", "k", "val") if k in input_dict)
                val = input_dict[matched_k]
            elif p_name in ("s", "str", "string") and any(k in input_dict for k in ("s", "str", "string")):
                matched_k = next(k for k in ("s", "str", "string") if k in input_dict)
                val = input_dict[matched_k]
            # 3. Positional match
            elif i < len(input_keys):
                val = input_dict[input_keys[i]]
            # 4. Deduced length parameter (e.g. n) if test_input didn't supply it
            elif p_cat == "int" and p_name.lower() in ("n", "size", "length", "len") and first_vec_name is not None:
                decls.append(f"int {p_name} = (int){first_vec_name}.size();")
                call_args_list.append(p_name)
                continue
            else:
                val = 0 if p_cat == "int" else (False if p_cat == "bool" else "")

            if p_cat in ("int_list", "bool_list", "string_list") and first_vec_name is None:
                first_vec_name = p_name

            decls.append(f"{p_type} {p_name} = {cpp_literal(p_cat, val)};")
            call_args_list.append(p_name)
    else:
        for name, val in input_dict.items():
            cat = infer_category(val)
            if cat in ("int_list", "bool_list", "string_list") and first_vec_name is None:
                first_vec_name = name
            decls.append(f"{CPP_TYPE[cat]} {name} = {cpp_literal(cat, val)};")
            call_args_list.append(name)

    call_args = ", ".join(call_args_list)

    if expected_output is not None:
        try:
            out_cat = infer_category(expected_output)
        except Exception:
            out_cat = "int"
    elif ret_type:
        if "vector" in ret_type or "list" in ret_type.lower():
            out_cat = "int_list"
        elif "bool" in ret_type.lower():
            out_cat = "bool"
        elif "string" in ret_type.lower():
            out_cat = "string"
        else:
            out_cat = "int"
    else:
        out_cat = "int"

    print_block = ""
    if out_cat == "bool":
        print_block = 'cout << boolalpha << result << endl;'
    elif out_cat == "int":
        print_block = 'cout << result << endl;'
    elif out_cat == "string":
        print_block = 'cout << "\\"" << result << "\\"" << endl;'
    elif out_cat in ("int_list", "bool_list", "string_list"):
        is_string = out_cat == "string_list"
        print_block = (
            'cout << "[";\n'
            '    for (size_t i = 0; i < result.size(); i++) {\n'
            + ('        cout << "\\"" << result[i] << "\\"";\n' if is_string else '        cout << result[i];\n')
            + '        if (i + 1 < result.size()) cout << ",";\n'
            '    }\n'
            '    cout << "]" << endl;'
        )
    else:
        print_block = 'cout << result << endl;'

    if not has_class:
        includes = "\n".join([l for l in student_code.splitlines() if l.strip().startswith("#include") or l.strip().startswith("using ")])
        body = "\n".join([l for l in student_code.splitlines() if not (l.strip().startswith("#include") or l.strip().startswith("using "))])
        class_code = f"{includes}\nclass Solution {{\npublic:\n{body}\n}};"
    else:
        class_code = student_code

    if ret_type == "void":
        exec_block = f"""
    sol.{function_name}({call_args});
    cout << "__EVAL_RESULT__:";
"""
        if first_vec_name:
            exec_block += f"""
    cout << "[";
    for (size_t i = 0; i < {first_vec_name}.size(); i++) {{
        cout << {first_vec_name}[i];
        if (i + 1 < {first_vec_name}.size()) cout << ",";
    }}
    cout << "]" << endl;
"""
        else:
            exec_block += '    cout << "null" << endl;\n'
    else:
        exec_block = f"""
    auto result = sol.{function_name}({call_args});
    cout << "__EVAL_RESULT__:";
    {print_block}
"""

    harness = "#include <iostream>\n#include <vector>\n#include <string>\n#include <algorithm>\n#include <cmath>\nusing namespace std;\n\n"
    harness += class_code + "\n\n"
    harness += "int main() {\n"
    harness += "    Solution sol;\n"
    for d in decls:
        harness += "    " + d + "\n"
    harness += exec_block
    harness += "    return 0;\n"
    harness += "}\n"
    return harness