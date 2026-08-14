"""
Builds runnable Java/C++ test-runner code around a student's submitted function,
by inferring types (int, bool, string, int[], string[]) from the JSON test case values.

Limitation: only supports these primitive/array types. Nested objects, floats,
2D arrays, or custom classes are NOT supported and will fail to compile.
"""


def infer_category(value):
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        if all(isinstance(v, bool) for v in value):
            return "bool_list"
        if all(isinstance(v, int) for v in value):
            return "int_list"
        if all(isinstance(v, str) for v in value):
            return "string_list"
    raise ValueError(f"Unsupported type for value: {value!r}")


# ---------------- JAVA ----------------

JAVA_TYPE = {
    "bool": "boolean", "int": "int", "string": "String",
    "bool_list": "boolean[]", "int_list": "int[]", "string_list": "String[]",
}


def java_literal(category, value):
    if category == "bool":
        return "true" if value else "false"
    if category == "int":
        return str(value)
    if category == "string":
        return '"' + value.replace('"', '\\"') + '"'
    if category == "int_list":
        return "new int[]{" + ",".join(str(v) for v in value) + "}"
    if category == "bool_list":
        return "new boolean[]{" + ",".join("true" if v else "false" for v in value) + "}"
    if category == "string_list":
        return "new String[]{" + ",".join('"' + v.replace('"', '\\"') + '"' for v in value) + "}"


def java_print_expr(category):
    if category in ("bool", "int"):
        return "System.out.println(result);"
    if category == "string":
        return 'System.out.println("\\"" + result + "\\"");'
    if category == "int_list":
        return "System.out.println(joinIntArray(result));"
    if category == "bool_list":
        return "System.out.println(joinBoolArray(result));"
    if category == "string_list":
        return "System.out.println(joinStringArray(result));"


def build_java_harness(student_code, function_name, test_input: dict, expected_output):
    param_names = list(test_input.keys())
    decls = []
    for name in param_names:
        cat = infer_category(test_input[name])
        decls.append(f"{JAVA_TYPE[cat]} {name} = {java_literal(cat, test_input[name])};")

    out_cat = infer_category(expected_output)
    call_args = ", ".join(param_names)
    print_stmt = java_print_expr(out_cat)

    helpers = """
    static String joinIntArray(int[] arr) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) { sb.append(arr[i]); if (i < arr.length - 1) sb.append(","); }
        sb.append("]"); return sb.toString();
    }
    static String joinBoolArray(boolean[] arr) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) { sb.append(arr[i]); if (i < arr.length - 1) sb.append(","); }
        sb.append("]"); return sb.toString();
    }
    static String joinStringArray(String[] arr) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) { sb.append("\\"" + arr[i] + "\\""); if (i < arr.length - 1) sb.append(","); }
        sb.append("]"); return sb.toString();
    }
"""

    harness = student_code + "\n\n"
    harness += "public class Main {\n"
    harness += helpers
    harness += "    public static void main(String[] args) throws Exception {\n"
    harness += "        Solution sol = new Solution();\n"
    for d in decls:
        harness += "        " + d + "\n"
    harness += f"        var result = sol.{function_name}({call_args});\n"
    harness += "        " + print_stmt + "\n"
    harness += "    }\n"
    harness += "}\n"
    return harness


# ---------------- C++ ----------------

CPP_TYPE = {
    "bool": "bool", "int": "int", "string": "string",
    "bool_list": "vector<bool>", "int_list": "vector<int>", "string_list": "vector<string>",
}


def cpp_literal(category, value):
    if category == "bool":
        return "true" if value else "false"
    if category == "int":
        return str(value)
    if category == "string":
        return '"' + value.replace('"', '\\"') + '"'
    if category == "int_list":
        return "{" + ",".join(str(v) for v in value) + "}"
    if category == "bool_list":
        return "{" + ",".join("true" if v else "false" for v in value) + "}"
    if category == "string_list":
        return "{" + ",".join('"' + v.replace('"', '\\"') + '"' for v in value) + "}"


def build_cpp_harness(student_code, function_name, test_input: dict, expected_output):
    param_names = list(test_input.keys())
    decls = []
    for name in param_names:
        cat = infer_category(test_input[name])
        decls.append(f"{CPP_TYPE[cat]} {name} = {cpp_literal(cat, test_input[name])};")

    out_cat = infer_category(expected_output)
    call_args = ", ".join(param_names)

    print_block = ""
    if out_cat in ("bool", "int"):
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

    harness = "#include <bits/stdc++.h>\nusing namespace std;\n\n"
    harness += student_code + "\n\n"
    harness += "int main() {\n"
    harness += "    Solution sol;\n"
    for d in decls:
        harness += "    " + d + "\n"
    harness += f"    auto result = sol.{function_name}({call_args});\n"
    harness += "    " + print_block + "\n"
    harness += "    return 0;\n"
    harness += "}\n"
    return harness