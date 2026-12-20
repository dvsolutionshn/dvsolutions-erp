import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import 'clinical_api.dart';
import 'clinical_form_models.dart';
import 'clinical_invoice_models.dart';
import 'clinical_state.dart';

/// One company-bound invoice intent. No drafts, searches or recent IDs persist.
class ClinicalInvoiceController extends ChangeNotifier {
  ClinicalInvoiceController(this.session) : _scope = session.generation {
    session.addListener(_privacy);
  }
  final ClinicalSessionController session;
  final int _scope;
  bool _disposed = false;
  int _request = 0, _clientRequest = 0, _productRequest = 0;
  ClinicalInvoiceForm? definition;
  ClinicalInvoiceClient? client;
  List<ClinicalInvoiceClient> clients = const [];
  List<ClinicalInvoiceProduct> products = const [];
  List<ClinicalInvoiceAccount> accounts = const [];
  final lines = <ClinicalInvoiceLine>[];
  final recentIds = <String>[];
  final recentProducts = <String, ClinicalInvoiceProduct>{};
  String date = '', method = '', reference = '', category = 'todos';
  String? accountId, savedId, message;
  ClinicalFailure? failure;
  Map<String, List<String>> fieldErrors = const {};
  List<String> nonFieldErrors = const [];
  bool loading = false, saving = false, ambiguous = false, needsReload = false;
  bool searchingClients = false, searchingProducts = false;
  bool get current =>
      !_disposed && session.ready && session.generation == _scope;
  bool get editable =>
      current &&
      definition != null &&
      !loading &&
      !saving &&
      !ambiguous &&
      !needsReload &&
      savedId == null;
  bool get permitted =>
      session.bootstrap?.capabilities.allows('invoice_create') == true;
  bool get dirty => client != null || lines.isNotEmpty || reference.isNotEmpty;

  void _privacy() {
    if (current) return;
    _request++;
    _clientRequest++;
    _productRequest++;
    definition = null;
    client = null;
    clients = const [];
    products = const [];
    accounts = const [];
    lines.clear();
    recentIds.clear();
    recentProducts.clear();
    date = '';
    method = '';
    reference = '';
    accountId = null;
    savedId = null;
    failure = null;
    message = null;
    fieldErrors = const {};
    nonFieldErrors = const [];
    loading = false;
    saving = false;
    searchingClients = false;
    searchingProducts = false;
    if (!_disposed) notifyListeners();
  }

  void _fail(Object error) {
    final safe = error is ClinicalFailure
        ? error
        : const ClinicalFailure('network_unavailable');
    if (safe.endsSession) {
      session.invalidate(safe);
      return;
    }
    failure = safe;
  }

  Future<void> load() async {
    if (!current || !permitted || saving || ambiguous || dirty) return;
    final ticket = ++_request;
    loading = true;
    failure = null;
    notifyListeners();
    try {
      final form = await session.api.invoiceForm();
      final fetched = <ClinicalInvoiceAccount>[];
      int? next = 1;
      while (next != null) {
        if (!current || ticket != _request) return;
        final page = await session.api.invoiceAccounts(page: next);
        fetched.addAll(page.items);
        next = page.nextPage;
        if (fetched.length > 1000 ||
            fetched.map((v) => v.id).toSet().length != fetched.length) {
          throw const ClinicalFailure('invalid_response');
        }
      }
      if (!current || ticket != _request) return;
      definition = form;
      accounts = List.unmodifiable(fetched);
      for (final field in form.form.fields) {
        if (field.name == 'fecha') date = '${field.value ?? ''}';
        if (field.name == 'metodo') method = '${field.value ?? ''}';
        if (field.name == 'referencia') reference = '${field.value ?? ''}';
      }
      if (method.isEmpty) method = 'efectivo';
      _defaultAccount();
      needsReload = false;
    } catch (error) {
      if (current && ticket == _request) _fail(error);
    } finally {
      if (current && ticket == _request) {
        loading = false;
        notifyListeners();
      }
    }
  }

  void _defaultAccount() {
    final preferred = method == 'efectivo' ? 'caja' : 'banco';
    final matches = accounts.where((item) => item.kind == preferred);
    accountId = matches.isNotEmpty
        ? matches.first.id
        : accounts.firstOrNull?.id;
  }

  void changeMethod(String value) {
    if (!editable) return;
    method = value;
    _defaultAccount();
    notifyListeners();
  }

  void changed() {
    if (editable) {
      failure = null;
      message = null;
      notifyListeners();
    }
  }

  void selectClient(ClinicalInvoiceClient value) {
    if (!editable) return;
    client = value;
    clients = const [];
    message = null;
    notifyListeners();
  }

  void clientTextChanged(String value) {
    if (!editable) return;
    if (client?.name != value) client = null;
    _clientRequest++;
    clients = const [];
    notifyListeners();
  }

  void productTextChanged() {
    if (!editable) return;
    _productRequest++;
    products = const [];
    searchingProducts = false;
    notifyListeners();
  }

  Future<void> searchClients(String query) async {
    if (!editable) return;
    final ticket = ++_clientRequest;
    clients = const [];
    searchingClients = query.trim().length >= 2;
    notifyListeners();
    if (!searchingClients) return;
    try {
      final page = await session.api.invoiceClients(query);
      if (editable && ticket == _clientRequest) clients = page.items;
    } catch (error) {
      if (current && ticket == _clientRequest) _fail(error);
    } finally {
      if (current && ticket == _clientRequest) {
        searchingClients = false;
        notifyListeners();
      }
    }
  }

  Future<void> searchProducts(String query) async {
    if (!editable) return;
    final ticket = ++_productRequest;
    products = const [];
    if (category == 'recientes') {
      products = recentIds
          .map((id) => recentProducts[id]!)
          .where(
            (p) => '${p.name} ${p.code}'.toLowerCase().contains(
              query.toLowerCase().trim(),
            ),
          )
          .toList(growable: false);
      searchingProducts = false;
      notifyListeners();
      return;
    }
    if (category == 'todos' && query.trim().isEmpty) {
      searchingProducts = false;
      notifyListeners();
      return;
    }
    searchingProducts = true;
    notifyListeners();
    try {
      final found = <ClinicalInvoiceProduct>[];
      int? number = 1;
      while (number != null) {
        final page = await session.api.invoiceProducts(query, page: number);
        if (!editable || ticket != _productRequest) return;
        found.addAll(page.items);
        number = page.nextPage;
        if (found.map((p) => p.id).toSet().length != found.length ||
            found.length > 5000) {
          throw const ClinicalFailure('invalid_response');
        }
        if (found
                .where((p) => category == 'todos' || p.kind == category)
                .length >=
            10) {
          break;
        }
      }
      if (editable && ticket == _productRequest) {
        products = List.unmodifiable(found);
      }
    } catch (error) {
      if (current && ticket == _productRequest) _fail(error);
    } finally {
      if (current && ticket == _productRequest) {
        searchingProducts = false;
        notifyListeners();
      }
    }
  }

  void add(ClinicalInvoiceProduct product) {
    if (!editable) return;
    final existing = lines
        .where((line) => line.product.id == product.id)
        .firstOrNull;
    if (existing != null) {
      existing.quantity = _quantity(
        (double.tryParse(existing.quantity) ?? 0) + 1,
      );
    } else if (lines.length < definition!.maxLines) {
      lines.add(ClinicalInvoiceLine(product));
    } else {
      message = 'La factura admite hasta ${definition!.maxLines} conceptos.';
      notifyListeners();
      return;
    }
    recentIds.remove(product.id);
    recentIds.insert(0, product.id);
    recentProducts[product.id] = product;
    if (recentIds.length > 12) recentProducts.remove(recentIds.removeLast());
    products = const [];
    _productRequest++;
    message = null;
    notifyListeners();
  }

  void quantity(ClinicalInvoiceLine line, int delta) {
    if (!editable) return;
    final value = (double.tryParse(line.quantity) ?? 0) + delta;
    line.quantity = _quantity(value < .01 ? .01 : value);
    notifyListeners();
  }

  String _quantity(double value) => value.toStringAsFixed(2);
  void remove(ClinicalInvoiceLine line) {
    if (editable) {
      lines.remove(line);
      notifyListeners();
    }
  }

  String _shape(ClinicalInvoiceForm value) {
    Map<String, Object?> field(ClinicalFormField f) => {
      'name': f.name,
      'label': f.label,
      'type': f.type,
      'required': f.required,
      'readonly': f.readOnly,
      'max': f.maxLength,
      'help': f.helpText,
      'lookup': f.lookupField,
      'choices': [
        for (final c in f.choices) [c.value, c.label],
      ],
      'condition': f.enabledIf == null
          ? null
          : [f.enabledIf!.field, f.enabledIf!.value],
    };
    return jsonEncode({
      'scope': value.form.workspaceScope?.toJson(),
      'id': value.form.id,
      'sections': [
        for (final s in value.form.sections)
          {
            'title': s.title,
            'fields': [for (final f in s.fields) field(f)],
          },
      ],
      'line_fields': [for (final f in value.lineFields) field(f)],
      'max': value.maxLines,
      'tax': value.pricesIncludeTax,
      'create': value.canCreateProduct,
      'confirmation': value.form.submitConfirmation == null
          ? null
          : [
              value.form.submitConfirmation!.field,
              value.form.submitConfirmation!.value,
              value.form.submitConfirmation!.always,
              value.form.submitConfirmation!.title,
              value.form.submitConfirmation!.message,
              value.form.submitConfirmation!.confirmLabel,
            ],
    });
  }

  void auxiliaryUnconfirmed() {
    if (!current) return;
    needsReload = true;
    message = 'El producto quedó sin confirmar. La factura se conserva sin enviar. Revisá ese guardado antes de recargar expresamente.';
    notifyListeners();
  }

  /// Explicit grant renewal only. It never submits or resets the RAM draft.
  Future<bool> renew() async {
    if (!current ||
        !permitted ||
        definition == null ||
        loading ||
        saving ||
        ambiguous ||
        savedId != null ||
        session.saveWarning != null) {
      return false;
    }
    final prior = definition!, ticket = ++_request;
    loading = true;
    failure = null;
    notifyListeners();
    try {
      final fresh = await session.api.invoiceForm();
      final offered = <ClinicalInvoiceAccount>[];
      int? page = 1;
      while (page != null) {
        final result = await session.api.invoiceAccounts(page: page);
        if (!current || ticket != _request) return false;
        offered.addAll(result.items);
        page = result.nextPage;
        if (offered.length > 1000 ||
            offered.map((v) => v.id).toSet().length != offered.length) {
          throw const ClinicalFailure('invalid_response');
        }
      }
      if (!current || ticket != _request) return false;
      if (_shape(prior) != _shape(fresh) ||
          (accountId != null && !offered.any((a) => a.id == accountId))) {
        needsReload = true;
        message = 'El formulario o la cuenta autorizada cambió. El borrador se conserva sin enviar; no se reemplazaron los datos ingresados.';
        return false;
      }
      definition = fresh;
      accounts = List.unmodifiable(offered);
      needsReload = false;
      message = 'Formulario actualizado. Se conservaron el cliente, la fecha, los conceptos, las notas y el pago. Revisá antes de emitir.';
      return true;
    } catch (error) {
      if (current && ticket == _request) {
        needsReload = true;
        _fail(error);
      }
      return false;
    } finally {
      if (current && ticket == _request) {
        loading = false;
        notifyListeners();
      }
    }
  }

  Future<bool> rebaseAfterProduct(ClinicalInvoiceProduct product) async {
    if (!editable || session.saveWarning != null) {
      auxiliaryUnconfirmed();
      return false;
    }
    final prior = definition!, ticket = ++_request;
    // The confirmed product belongs to this draft even if renewal is blocked.
    add(product);
    loading = true;
    notifyListeners();
    try {
      final fresh = await session.api.invoiceForm();
      if (!current || ticket != _request) return false;
      if (_shape(prior) != _shape(fresh)) {
        needsReload = true;
        message = 'El formulario cambió después de crear el producto. El borrador se conserva sin enviar; revisalo antes de recargar.';
        return false;
      }
      definition = fresh;
      message =
          '${product.name} fue creado y agregado sin borrar los conceptos anteriores.';
      return true;
    } catch (error) {
      if (current && ticket == _request) {
        needsReload = true;
        _fail(error);
        message = 'No se pudo actualizar la revisión de la factura. El borrador se conserva sin enviar.';
      }
      return false;
    } finally {
      if (current && ticket == _request) {
        loading = false;
        notifyListeners();
      }
    }
  }

  String? validate() {
    if (client == null) {
      return 'Selecciona el cliente o paciente antes de facturar.';
    }
    if (lines.isEmpty) return 'Agrega al menos un producto o servicio.';
    if (accountId == null) {
      return 'Selecciona la caja o banco donde ingresó el pago.';
    }
    if (date.isEmpty) return 'Selecciona la fecha de la factura.';
    for (final line in lines) {
      final quantity = double.tryParse(line.quantity),
          price = double.tryParse(line.price);
      if (!RegExp(r'^[0-9]+(?:\.[0-9]{1,2})?$').hasMatch(line.quantity) ||
          quantity == null ||
          !quantity.isFinite ||
          quantity <= 0 ||
          !RegExp(r'^[0-9]+(?:\.[0-9]{1,2})?$').hasMatch(line.price) ||
          price == null ||
          !price.isFinite ||
          price < 0 ||
          line.note.length > 1000) {
        return 'Revisá la cantidad, el precio y la nota de cada concepto.';
      }
    }
    return null;
  }

  Future<bool> save() async {
    if (!editable || !permitted || session.saveWarning != null) return false;
    message = validate();
    if (message != null) {
      notifyListeners();
      return false;
    }
    final fields = <String, Object?>{
      'client_ref': client!.toJson(),
      'fecha': date,
      'metodo': method,
      'cuenta_financiera': accountId,
      'referencia': reference.isEmpty ? 'Factura rápida app' : reference,
      'lines': [for (final line in lines) line.toJson()],
    };
    saving = true;
    failure = null;
    fieldErrors = const {};
    nonFieldErrors = const [];
    final intent = session.beginNativeSave(ClinicalFormResource.workspace),
        ticket = ++_request;
    notifyListeners();
    try {
      final id = await session.api.saveInvoice(definition!, fields);
      session.finishNativeSave(intent, confirmed: true);
      if (!current || ticket != _request) return false;
      savedId = id;
      lines.clear();
      client = null;
      clients = const [];
      products = const [];
      reference = '';
      message = 'Factura creada correctamente.';
      return true;
    } on ClinicalValidationFailure catch (error) {
      session.finishNativeSave(intent, confirmed: true);
      if (current && ticket == _request) {
        fieldErrors = error.fieldErrors;
        nonFieldErrors = error.nonFieldErrors;
        failure = error;
      }
      return false;
    } catch (error) {
      final safe = error is ClinicalFailure
          ? error
          : const ClinicalFailure('network_unavailable');
      final uncertain =
          safe.code == 'network_unavailable' ||
          safe.code == 'invalid_response' ||
          safe.status >= 500 ||
          safe.status == 0;
      session.finishNativeSave(intent, confirmed: !uncertain);
      if (current && ticket == _request) {
        ambiguous = uncertain;
        if (!uncertain) needsReload = true;
        _fail(safe);
      }
      return false;
    } finally {
      if (current && ticket == _request) {
        saving = false;
        notifyListeners();
      }
    }
  }

  @override
  void dispose() {
    _disposed = true;
    session.removeListener(_privacy);
    _request++;
    _clientRequest++;
    _productRequest++;
    lines.clear();
    recentIds.clear();
    recentProducts.clear();
    clients = const [];
    products = const [];
    accounts = const [];
    definition = null;
    client = null;
    reference = '';
    super.dispose();
  }
}
