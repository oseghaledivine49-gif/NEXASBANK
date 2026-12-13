#define PY_SSIZE_T_CLEAN
#include <Python.h>

static PyObject* validate_transfer(PyObject*, PyObject* args) noexcept {
    long long amount_kobo;
    long long balance_kobo;

    if (!PyArg_ParseTuple(args, "LL", &amount_kobo, &balance_kobo)) {
        return nullptr;
    }

    if (amount_kobo <= 0) {
        PyErr_SetString(PyExc_ValueError, "Amount must be positive");
        return nullptr;
    }

    if (balance_kobo < amount_kobo) {
        PyErr_SetString(PyExc_ValueError, "Insufficient funds");
        return nullptr;
    }

    Py_RETURN_NONE;
}

static PyMethodDef ledger_methods[] = {
    {
        "validate_transfer",
        validate_transfer,
        METH_VARARGS,
        "Validate a transfer amount and source account balance."
    },
    {nullptr, nullptr, 0, nullptr}
};

static PyModuleDef ledger_module = {
    PyModuleDef_HEAD_INIT,
    "ledger",
    "Native ledger validation helpers.",
    -1,
    ledger_methods
};

PyMODINIT_FUNC PyInit_ledger() {
    return PyModule_Create(&ledger_module);
}
