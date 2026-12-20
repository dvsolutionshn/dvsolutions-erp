import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_form_models.dart';
import '../clinical_form_state.dart';
import '../clinical_state.dart';
import '../clinical_registration_state.dart'
    show RegistrationClipboard, SystemRegistrationClipboard;
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_extras.dart';
import 'clinical_purchase_fields.dart';
import 'clinical_appointment_fields.dart';
import 'clinical_delivery_composer_screen.dart';

const _readOnlyFormFailures = {
  'note_locked',
  'control_locked',
  'linked_control_read_only',
  'document_locked',
  'delivery_unknown',
  'delivery_sent',
};

String _invoiceSubmitLabel(String action) => switch (action) {
  'date' => 'Guardar fecha',
  'fiscal' => 'Guardar corrección fiscal',
  'void' || 'payment_void' => 'Confirmar anulación',
  'delete_draft' || 'delete_historical' => 'Eliminar definitivamente',
  'payment_create' => 'Revisar cobro',
  'payment_edit' => 'Revisar corrección',
  'send' => 'Enviar por WhatsApp',
  _ => 'Guardar cambios',
};

Future<String?> showClinicalForm(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalFormResource resource,
  String? id,
  ClinicalNoteScope? noteScope,
  String? patientId,
  String? documentKind,
  String? documentCategory,
  ClinicalControlScope? controlScope,
  ClinicalLinkedControlScope? linkedScope,
  ClinicalLinkedControlCreateScope? linkedCreateScope,
  ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope,
  String? sourceCompanyName,
  ClinicalAppointmentActionScope? appointmentScope,
  ClinicalStockScope? stockScope,
  ClinicalWorkspaceScope? workspaceScope,
  ClinicalInvoiceActionScope? invoiceActionScope,
  ValueChanged<ClinicalSavedResult>? onSaved,
}) => showModalBottomSheet<String>(
  context: context,
  isScrollControlled: true,
  isDismissible: false,
  enableDrag: false,
  useSafeArea: true,
  builder: (context) => ClinicalFormScreen(
    session: session,
    resource: resource,
    id: id,
    noteScope: noteScope,
    patientId: patientId,
    documentKind: documentKind,
    documentCategory: documentCategory,
    controlScope: controlScope,
    linkedScope: linkedScope,
    linkedCreateScope: linkedCreateScope,
    appointmentAuxiliaryScope: appointmentAuxiliaryScope,
    sourceCompanyName: sourceCompanyName,
    appointmentScope: appointmentScope,
    stockScope: stockScope,
    workspaceScope: workspaceScope,
    invoiceActionScope: invoiceActionScope,
    onSaved: onSaved,
  ),
);

class ClinicalFormScreen extends StatefulWidget {
  const ClinicalFormScreen({
    super.key,
    required this.session,
    required this.resource,
    this.id,
    this.noteScope,
    this.patientId,
    this.documentKind,
    this.documentCategory,
    this.controlScope,
    this.linkedScope,
    this.linkedCreateScope,
    this.appointmentAuxiliaryScope,
    this.sourceCompanyName,
    this.appointmentScope,
    this.stockScope,
    this.workspaceScope,
    this.invoiceActionScope,
    this.onSaved,
    this.clipboard = const SystemRegistrationClipboard(),
  });
  final ClinicalSessionController session;
  final ClinicalFormResource resource;
  final String? id;
  final ClinicalNoteScope? noteScope;
  final String? patientId, documentKind, documentCategory;
  final ClinicalControlScope? controlScope;
  final ClinicalLinkedControlScope? linkedScope;
  final ClinicalLinkedControlCreateScope? linkedCreateScope;
  final ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope;
  final String? sourceCompanyName;
  final ClinicalAppointmentActionScope? appointmentScope;
  final ClinicalStockScope? stockScope;
  final ClinicalWorkspaceScope? workspaceScope;
  final ClinicalInvoiceActionScope? invoiceActionScope;
  final ValueChanged<ClinicalSavedResult>? onSaved;
  final RegistrationClipboard clipboard;
  @override
  State<ClinicalFormScreen> createState() => _ClinicalFormScreenState();
}

class _ClinicalFormScreenState extends State<ClinicalFormScreen> {
  bool get _nonRepeatable =>
      widget.invoiceActionScope != null ||
      widget.appointmentAuxiliaryScope != null ||
      widget.linkedCreateScope != null;
  late final ClinicalFormController _state;
  final _formKey = GlobalKey<FormState>();
  final _text = <String, TextEditingController>{};
  final _retiredText = <TextEditingController>[];
  ClinicalFormDefinition? _rendered;
  String? _completedDelivery;
  String? _preconsultationDelivery;
  bool _preconsultationSending = false;
  bool _allowClose = false,
      _closing = false,
      _savedHandled = false,
      _linkedDraftHandled = false,
      _confirming = false;

  @override
  void initState() {
    super.initState();
    _state = ClinicalFormController(
      widget.session,
      widget.resource,
      id: widget.id,
      noteScope: widget.noteScope,
      patientId: widget.patientId,
      documentKind: widget.documentKind,
      documentCategory: widget.documentCategory,
      controlScope: widget.controlScope,
      linkedScope: widget.linkedScope,
      linkedCreateScope: widget.linkedCreateScope,
      appointmentAuxiliaryScope: widget.appointmentAuxiliaryScope,
      appointmentScope: widget.appointmentScope,
      stockScope: widget.stockScope,
      workspaceScope: widget.workspaceScope,
      invoiceActionScope: widget.invoiceActionScope,
      clipboard: widget.clipboard,
    )..addListener(_changed);
    unawaited(_state.load());
  }

  void _clearText() {
    for (final controller in _text.values) {
      controller.clear();
      _retiredText.add(controller);
    }
    _text.clear();
    // Drop PHI now; old EditableText widgets unmount before disposal next frame.
    WidgetsBinding.instance.addPostFrameCallback((_) {
      for (final controller in _retiredText) {
        controller.dispose();
      }
      _retiredText.clear();
    });
  }

  void _changed() {
    if (!_state.current) {
      _completedDelivery = null;
      _preconsultationDelivery = null;
    } else if (_state.workspaceResult?.invoiceDeliveryStatus != null) {
      _completedDelivery = _state.workspaceResult!.invoiceDeliveryStatus;
    }
    final definition = _state.definition;
    if (!identical(definition, _rendered)) {
      _linkedDraftHandled = false;
      if (definition == null) FocusManager.instance.primaryFocus?.unfocus();
      _clearText();
      _rendered = definition;
      if (definition != null) {
        for (final field in definition.fields) {
          if (!field.readOnly &&
              !_longLegacy(field) &&
              !{
                'boolean',
                'relation',
                'choice',
                'multichoice',
                'unsupported',
              }.contains(field.type)) {
            _text[field.name] = TextEditingController(
              text: '${field.value ?? ''}',
            );
          }
        }
      }
    }
    for (final entry in _text.entries) {
      final value = _state.values[entry.key];
      if (value is String && entry.value.text != value) {
        entry.value.value = TextEditingValue(
          text: value,
          selection: TextSelection.collapsed(offset: value.length),
        );
      }
    }
    if (_state.savedId != null && !_savedHandled) {
      _savedHandled = true;
      _allowClose = true;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _state.current && _state.savedId != null) {
          widget.onSaved?.call(
            ClinicalSavedResult(
              _state.savedId!,
              selected: _state.savedSelection,
              invoiceDeliveryStatus: _completedDelivery,
              outcome: _completedDelivery == null
                  ? 'saved'
                  : 'delivery_$_completedDelivery',
            ),
          );
          Navigator.pop(context, _state.savedId);
        }
      });
    }
    if (_state.linkedSave?.draftSaved == true && !_linkedDraftHandled) {
      _linkedDraftHandled = true;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted &&
            _state.current &&
            _state.linkedSave?.draftSaved == true) {
          _formKey.currentState?.validate();
        }
      });
    }
    if (mounted) setState(() {});
  }

  Future<void> _close() async {
    if (_closing || (_state.current && (_state.saving || _state.copying))) {
      return;
    }
    if (_state.current && _state.workspaceResult != null) {
      _state.acknowledgeWorkspaceResult();
      return;
    }
    if (_state.current && _state.reviewResult != null) {
      _closing = true;
      final result = _state.reviewResult!;
      final accepted = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text(
            'Compra guardada; requiere revisión administrativa',
          ),
          content: SingleChildScrollView(
            child: Text(
              [
                'El guardado está confirmado. No registres esta compra otra vez.',
                ...result.warnings,
              ].join('\n\n'),
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('Seguir revisando'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('Entendido, cerrar'),
            ),
          ],
        ),
      );
      _closing = false;
      if (mounted && accepted == true) _state.acknowledgeReviewResult();
      return;
    }
    _closing = true;
    var close = true;
    if (_state.current && _state.ambiguous) {
      close =
          await showDialog<bool>(
            context: context,
            builder: (context) => AlertDialog(
              title: const Text('Guardado sin confirmar'),
              content: Text(
                !_nonRepeatable
                    ? 'El servidor podría haber guardado este registro. Si cerrás, se descartará el intento que permite comprobarlo. Consultá la lista antes de crear otro registro para evitar duplicados.'
                    : 'El resultado quedó sin confirmar. No se volverá a enviar este intento. Cerrá y consultá el estado del registro antes de realizar otra acción.',
              ),
              actions: [
                TextButton(
                  onPressed: () => Navigator.pop(context, false),
                  child: Text(
                    !_nonRepeatable ? 'Seguir verificando' : 'Seguir revisando',
                  ),
                ),
                FilledButton(
                  onPressed: () => Navigator.pop(context, true),
                  child: const Text('Cerrar y consultar'),
                ),
              ],
            ),
          ) ??
          false;
    } else if (_state.current && _state.dirty) {
      close =
          await showDialog<bool>(
            context: context,
            builder: (context) => AlertDialog(
              title: const Text('¿Descartar cambios?'),
              content: const Text(
                'Los datos de este formulario no se han guardado.',
              ),
              actions: [
                TextButton(
                  onPressed: () => Navigator.pop(context, false),
                  child: const Text('Seguir editando'),
                ),
                FilledButton(
                  onPressed: () => Navigator.pop(context, true),
                  child: const Text('Descartar'),
                ),
              ],
            ),
          ) ??
          false;
    }
    if (mounted && close) {
      setState(() => _allowClose = true);
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) Navigator.pop(context);
      });
    }
    _closing = false;
  }

  Future<void> _reload() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Recargar formulario'),
        content: const Text(
          'Se volverán a consultar los valores actuales. Los datos sin guardar se descartarán.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Cancelar'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Recargar'),
          ),
        ],
      ),
    );
    if (mounted && confirmed == true && _state.current) await _state.load();
  }

  Future<void> _submit() async {
    if (_confirming ||
        _state.saving ||
        !_state.current ||
        (_nonRepeatable && _state.ambiguous)) {
      return;
    }
    FocusManager.instance.primaryFocus?.unfocus();
    if (_state.ambiguous ||
        widget.linkedCreateScope != null ||
        (_formKey.currentState?.validate() ?? false)) {
      final confirmation = _state.definition?.submitConfirmation;
      if (!_state.ambiguous &&
          _state.requiresSubmitConfirmation &&
          confirmation != null) {
        _confirming = true;
        final accepted = await showDialog<bool>(
          context: context,
          builder: (context) => AnimatedBuilder(
            animation: widget.session,
            builder: (context, _) => !_state.current
                ? AlertDialog(
                    title: const Text('El acceso cambió'),
                    content: const Text(
                      'Se quitó el formulario de la memoria. No se envió esta acción.',
                    ),
                    actions: [
                      TextButton(
                        onPressed: () => Navigator.pop(context, false),
                        child: const Text('Cerrar'),
                      ),
                    ],
                  )
                : AlertDialog(
                    title: Text(confirmation.title),
                    content: SingleChildScrollView(
                      child: Text(
                        widget.stockScope == null
                            ? _confirmationMessage(confirmation.message)
                            : '${confirmation.message}\n\nEmpresa: ${widget.session.bootstrap!.company.name}${_state.values['cantidad'] == null ? '' : '\nCantidad: ${_state.values['cantidad']}'}',
                      ),
                    ),
                    actions: [
                      TextButton(
                        onPressed: () => Navigator.pop(context, false),
                        child: const Text('Seguir editando'),
                      ),
                      FilledButton(
                        onPressed: () => Navigator.pop(context, true),
                        child: Text(confirmation.confirmLabel),
                      ),
                    ],
                  ),
          ),
        );
        _confirming = false;
        if (!mounted || !_state.current || accepted != true) return;
      }
      await _state.submit(confirmationAccepted: true);
    }
  }

  Future<void> _correctLinkedDraft() async {
    if (widget.linkedCreateScope == null) {
      await _state.load();
      return;
    }
    final linked = _state.linkedSave?.linkedControl;
    if (linked == null || !linked.canEdit) {
      await _close();
      return;
    }
    final result = await showClinicalForm(
      context,
      session: widget.session,
      resource: ClinicalFormResource.linkedControlSession,
      id: linked.scope.sessionId,
      linkedScope: linked.scope,
      sourceCompanyName: linked.sourceName,
    );
    if (mounted && _state.current && result != null) {
      widget.onSaved?.call(ClinicalSavedResult(result));
      setState(() => _allowClose = true);
      Navigator.pop(context, result);
    }
  }

  String _confirmationMessage(String message) {
    if (!{
      'payment_create',
      'payment_edit',
    }.contains(widget.invoiceActionScope?.action)) {
      return message;
    }
    String display(Object? value) => value is ClinicalRelationOption
        ? value.label
        : value is bool
        ? (value ? 'Sí' : 'No')
        : '${value ?? ''}';
    final review = <String>[
      for (final field in _state.definition!.fields)
        if (!field.readOnly && _state.fieldEnabled(field.name))
          '${field.label}: ${display(_state.values[field.name])}',
    ];
    return [message, ...review].join('\n\n');
  }

  @override
  void dispose() {
    _state.removeListener(_changed);
    _state.dispose();
    _clearText();
    for (final controller in _retiredText) {
      controller.dispose();
    }
    _retiredText.clear();
    _rendered = null;
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final current = _state.current;
    final title = widget.appointmentAuxiliaryScope != null
        ? (widget.appointmentAuxiliaryScope!.kind == 'patient'
              ? 'Nuevo paciente'
              : 'Nuevo tratamiento')
        : widget.linkedCreateScope != null
        ? 'Registrar sesión desde cita'
        : widget.invoiceActionScope != null
        ? (_state.definition?.title ?? 'Acción de factura')
        : widget.workspaceScope != null
        ? (_state.definition?.title ??
              _state.definition?.sections.firstOrNull?.title ??
              'Formulario autorizado')
        : widget.stockScope != null
        ? switch (widget.stockScope!.operation) {
            'lot' => 'Registrar lote nuevo',
            'entry' => 'Registrar entrada',
            'adjust' => 'Ajustar existencia',
            _ => 'Transferencia rápida',
          }
        : widget.appointmentScope != null
        ? switch (widget.appointmentScope!.action) {
            'reschedule' => 'Reagendar cita',
            'state' => 'Estado de la cita',
            'cancel' => 'Cancelar cita',
            'marks' => 'Marcas de la cita',
            _ => 'Acción de cita',
          }
        : widget.resource == ClinicalFormResource.controlCapacity
        ? 'Habilitar sesión adicional'
        : '${widget.id == null ? 'Crear' : 'Editar'} ${widget.resource.label}';
    return PopScope<String>(
      canPop:
          _allowClose ||
          !current ||
          (!_state.dirty &&
              !_state.saving &&
              !_state.ambiguous &&
              _state.workspaceResult == null &&
              _state.reviewResult == null),
      onPopInvokedWithResult: (didPop, result) {
        if (!didPop) unawaited(_close());
      },
      child: FractionallySizedBox(
        heightFactor: .96,
        child: Scaffold(
          resizeToAvoidBottomInset: true,
          backgroundColor: ClinicColors.background,
          appBar: AppBar(
            automaticallyImplyLeading: false,
            title: Text(
              title,
              style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
            ),
            actions: [
              IconButton(
                key: const Key('native-form-close'),
                tooltip: 'Cerrar formulario',
                onPressed: (_state.saving || _state.copying) && current
                    ? null
                    : _close,
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          body: SafeArea(
            top: false,
            child: !current
                ? ListView(
                    padding: const EdgeInsets.all(22),
                    children: [
                      ClinicCard(
                        child: Text(
                          widget.session.saveWarning == null
                              ? 'El acceso cambió o la app pasó a segundo plano. Los datos sin guardar se quitaron de la memoria.'
                              : 'Los datos locales se quitaron de la memoria. Un guardado quedó sin confirmar: al volver, revisá la lista antes de crear otro registro.',
                        ),
                      ),
                      const SizedBox(height: 18),
                      FilledButton(
                        onPressed: _close,
                        child: const Text('Cerrar'),
                      ),
                    ],
                  )
                : Form(
                    key: _formKey,
                    child: ListView(
                      padding: const EdgeInsets.fromLTRB(16, 12, 16, 28),
                      children: [
                        ClinicCard(
                          gradient: const LinearGradient(
                            colors: [ClinicColors.navy, ClinicColors.navy2],
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                widget.session.bootstrap!.company.name,
                                style: const TextStyle(
                                  color: Colors.white70,
                                  fontSize: 12,
                                ),
                              ),
                              const SizedBox(height: 8),
                              Text(
                                title,
                                style: const TextStyle(
                                  color: Colors.white,
                                  fontWeight: FontWeight.w800,
                                  fontSize: 24,
                                ),
                              ),
                              if (_state.definition?.patientName != null) ...[
                                const SizedBox(height: 8),
                                Text(
                                  _state.definition!.patientName!,
                                  key: const Key('native-form-patient-context'),
                                  style: const TextStyle(
                                    color: Colors.white,
                                    fontWeight: FontWeight.w700,
                                    fontSize: 17,
                                  ),
                                ),
                              ],
                              if (_state.definition?.subjectName != null) ...[
                                const SizedBox(height: 8),
                                Text(
                                  _state.definition!.subjectName!,
                                  key: const Key('native-form-user-context'),
                                  style: const TextStyle(
                                    color: Colors.white,
                                    fontWeight: FontWeight.w700,
                                    fontSize: 17,
                                  ),
                                ),
                              ],
                              if (widget.linkedScope != null ||
                                  widget.linkedCreateScope != null ||
                                  widget.appointmentScope != null ||
                                  _state.definition?.sourceName != null) ...[
                                const SizedBox(height: 8),
                                Text(
                                  'Origen: ${widget.sourceCompanyName ?? _state.definition?.sourceName ?? 'Hospital Mía'}${widget.linkedScope != null ? ' · Sesión vinculada a la cita' : ''}',
                                  key: const Key(
                                    'native-linked-control-source',
                                  ),
                                  style: const TextStyle(
                                    color: Colors.white,
                                    height: 1.5,
                                  ),
                                ),
                              ],
                              const SizedBox(height: 8),
                              const Text(
                                'Se usan los permisos y validaciones actuales del sistema.',
                                style: TextStyle(
                                  color: Colors.white70,
                                  height: 1.5,
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(height: 14),
                        if (widget.invoiceActionScope != null &&
                            _state.definition?.helpText?.isNotEmpty ==
                                true) ...[
                          ClinicCard(
                            child: Text(
                              _state.definition!.helpText!,
                              style: const TextStyle(height: 1.5),
                            ),
                          ),
                          const SizedBox(height: 14),
                        ],
                        if (_state.loading)
                          const ClinicReadFeedback(
                            status: ClinicReadStatus(loading: true),
                          ),
                        if (_state.failure != null)
                          ClinicCard(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.stretch,
                              children: [
                                Text(
                                  _state.failure!.message,
                                  style: const TextStyle(
                                    color: ClinicColors.danger,
                                    height: 1.5,
                                  ),
                                ),
                                for (final error in _state.nonFieldErrors)
                                  Padding(
                                    padding: const EdgeInsets.only(top: 8),
                                    child: Text(
                                      error,
                                      style: const TextStyle(
                                        color: ClinicColors.danger,
                                      ),
                                    ),
                                  ),
                                if (_state.definition == null)
                                  OutlinedButton(
                                    onPressed:
                                        _readOnlyFormFailures.contains(
                                          _state.failure?.code,
                                        )
                                        ? _close
                                        : _state.load,
                                    child: Text(
                                      _readOnlyFormFailures.contains(
                                            _state.failure?.code,
                                          )
                                          ? 'Volver a consultar'
                                          : 'Volver a intentar',
                                    ),
                                  ),
                              ],
                            ),
                          ),
                        if (_state.ambiguous) ...[
                          const SizedBox(height: 12),
                          ClinicCard(
                            child: Text(
                              !_nonRepeatable
                                  ? 'El resultado del guardado no se pudo confirmar. No cambies los datos ni crees otro registro. Podés verificar este mismo intento; el servidor reconocerá si ya se guardó. No se reintenta automáticamente.'
                                  : 'El resultado quedó sin confirmar. No se reenviará ni se habilitará otro intento automáticamente. Cerrá y consultá el registro antes de continuar.',
                              style: const TextStyle(height: 1.5),
                            ),
                          ),
                        ],
                        if (_state.linkedSave?.draftSaved == true) ...[
                          const SizedBox(height: 12),
                          ClinicCard(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.stretch,
                              children: [
                                const Text(
                                  'Borrador guardado; la sesión no se finalizó.',
                                  key: Key('native-linked-draft-saved'),
                                  style: TextStyle(
                                    fontWeight: FontWeight.w800,
                                    height: 1.5,
                                  ),
                                ),
                                const SizedBox(height: 10),
                                const Text(
                                  'Lo escrito quedó guardado como borrador. Revisá los campos indicados. Para corregir se consultará el borrador actual; no se reenviará el guardado automáticamente.',
                                  style: TextStyle(height: 1.5),
                                ),
                                for (final error in _state.nonFieldErrors)
                                  Padding(
                                    padding: const EdgeInsets.only(top: 8),
                                    child: Text(
                                      error,
                                      style: const TextStyle(
                                        color: ClinicColors.danger,
                                      ),
                                    ),
                                  ),
                                if (_state.linkedSave!.errorsNeedReload)
                                  const Padding(
                                    padding: EdgeInsets.only(top: 8),
                                    child: Text(
                                      'Este intento ya se había guardado. Volvé a consultar el formulario para revisar los datos pendientes.',
                                    ),
                                  ),
                                const SizedBox(height: 12),
                                FilledButton.icon(
                                  key: const Key('native-linked-draft-correct'),
                                  onPressed: _correctLinkedDraft,
                                  icon: const Icon(Icons.edit_outlined),
                                  label: const Text(
                                    'Corregir y volver a intentar',
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ],
                        if (_state.reviewResult != null)
                          ClinicCard(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.stretch,
                              children: [
                                const Text(
                                  'Compra guardada; requiere revisión administrativa',
                                  key: Key('workspace-review-result'),
                                  style: TextStyle(
                                    fontSize: 20,
                                    fontWeight: FontWeight.w800,
                                  ),
                                ),
                                const SizedBox(height: 12),
                                const Text(
                                  'El documento quedó guardado. No registres esta compra nuevamente. No se repetirá ningún envío automático.',
                                ),
                                for (final warning
                                    in _state.reviewResult!.warnings)
                                  Padding(
                                    padding: const EdgeInsets.only(top: 10),
                                    child: Text(warning),
                                  ),
                                const SizedBox(height: 16),
                                FilledButton(
                                  key: const Key('workspace-review-ack'),
                                  onPressed: _state.acknowledgeReviewResult,
                                  child: const Text(
                                    'Entendido; cerrar y revisar',
                                  ),
                                ),
                              ],
                            ),
                          ),
                        if (_state.workspaceResult != null)
                          _state.workspaceResult!.appointments != null
                              ? _appointmentsAcknowledgment()
                              : _state.workspaceResult!.invoiceDeliveryStatus ==
                                    null
                              ? _workspaceAcknowledgment()
                              : _invoiceDeliveryAcknowledgment(),
                        if (_state.definition != null) ...[
                          for (final section
                              in _state.definition!.sections) ...[
                            const SizedBox(height: 14),
                            _sectionCard(section),
                            if (widget.invoiceActionScope?.action == 'edit' &&
                                identical(
                                  section,
                                  _state.definition!.sections.first,
                                ) &&
                                _state.definition!.purchase != null) ...[
                              const SizedBox(height: 14),
                              ClinicalPurchaseFields(controller: _state),
                            ],
                          ],
                          if (_state.definition!.recipe != null) ...[
                            const SizedBox(height: 14),
                            ClinicalRecipeFields(controller: _state),
                          ],
                          if (_state.definition!.purchase != null &&
                              widget.invoiceActionScope?.action != 'edit') ...[
                            const SizedBox(height: 14),
                            ClinicalPurchaseFields(controller: _state),
                          ],
                          if (_state.definition!.appointment != null) ...[
                            const SizedBox(height: 14),
                            ClinicalAppointmentFields(controller: _state),
                          ],
                          if (_state.definition!.uploads.isNotEmpty) ...[
                            const SizedBox(height: 14),
                            ClinicalUploadFields(controller: _state),
                          ],
                          const SizedBox(height: 18),
                          Text(
                            widget.invoiceActionScope != null
                                ? 'Se conservan las validaciones fiscales, de inventario y contabilidad del procesamiento original. Los datos sin guardar se descartan al cerrar sesión o pasar la app a segundo plano. No se reintentan acciones con resultado desconocido.'
                                : widget.stockScope != null
                                ? 'Se usa la operación original de inventario. Revisá producto, lote, bodegas y cantidad. Los ajustes respetan FEFO y no se modifican facturas. Al pasar a segundo plano se descarta lo no guardado.'
                                : widget.workspaceScope?.photo == true
                                ? '${widget.workspaceScope!.feature == 'appointment_photos' ? 'Se añade una foto; las anteriores se conservan.' : 'Sólo se reemplaza la foto de este registro; el archivo anterior se conserva.'} Elegí una imagen JPG, PNG o WebP, sin cámara ni HEIC. El original del dispositivo no se modifica. La selección se descarta al cerrar sesión o pasar a segundo plano, salvo durante el selector iniciado aquí (hasta 2 minutos).'
                                : widget.workspaceScope?.manual == true
                                ? 'El PDF puede reemplazarse sólo al elegir otro archivo y guardar. Si no seleccionás otro, se conserva el PDF existente. Los datos y archivos seleccionados se descartan al cerrar sesión o pasar a segundo plano, salvo durante el selector iniciado aquí (hasta 2 minutos).'
                                : widget.resource ==
                                      ClinicalFormResource.document
                                ? 'Los datos sin guardar se descartan al cerrar sesión o pasar a segundo plano, salvo durante el selector de archivos iniciado aquí (hasta 2 minutos). El acceso se verifica al volver y el archivo original no se cambia.'
                                : 'Los datos sin guardar se descartan al cerrar sesión o pasar la app a segundo plano. Fotos, adjuntos y opciones avanzadas que no aparecen aquí se conservan; todavía no se editan desde esta pantalla.',
                            style: const TextStyle(
                              color: ClinicColors.muted,
                              fontSize: 12,
                              height: 1.5,
                            ),
                          ),
                          const SizedBox(height: 20),
                          if (_state.needsReload)
                            OutlinedButton(
                              onPressed:
                                  _state.ambiguous ||
                                      _readOnlyFormFailures.contains(
                                        _state.failure?.code,
                                      )
                                  ? _close
                                  : _reload,
                              child: Text(
                                _state.ambiguous ||
                                        _readOnlyFormFailures.contains(
                                          _state.failure?.code,
                                        )
                                    ? 'Cerrar y consultar'
                                    : 'Recargar formulario',
                              ),
                            )
                          else if (_state.linkedSave == null &&
                              widget.linkedCreateScope != null)
                            _linkedCreateButtons()
                          else if (_state.linkedSave == null)
                            FilledButton.icon(
                              key: const Key('native-form-submit'),
                              onPressed:
                                  _state.saving ||
                                      _state.loading ||
                                      (_nonRepeatable && _state.ambiguous)
                                  ? null
                                  : _submit,
                              icon: _state.saving
                                  ? const SizedBox(
                                      width: 18,
                                      height: 18,
                                      child: CircularProgressIndicator(
                                        strokeWidth: 2,
                                      ),
                                    )
                                  : const Icon(Icons.check),
                              label: Text(
                                _state.saving
                                    ? 'Guardando…'
                                    : _nonRepeatable && _state.ambiguous
                                    ? 'Resultado sin confirmar'
                                    : widget.invoiceActionScope != null
                                    ? _invoiceSubmitLabel(
                                        widget.invoiceActionScope!.action,
                                      )
                                    : _state.ambiguous
                                    ? 'Verificar el mismo intento'
                                    : widget.appointmentAuxiliaryScope != null
                                    ? widget.appointmentAuxiliaryScope!.kind ==
                                              'patient'
                                          ? 'Guardar paciente'
                                          : 'Guardar tratamiento'
                                    : widget.stockScope != null
                                    ? 'Revisar y guardar'
                                    : widget.workspaceScope?.photo == true
                                    ? widget.workspaceScope!.feature ==
                                              'appointment_photos'
                                          ? 'Añadir foto a la cirugía'
                                          : 'Guardar foto'
                                    : widget.workspaceScope?.action ==
                                          'configure'
                                    ? 'Guardar cambios'
                                    : widget.workspaceScope?.createsSeries ==
                                          true
                                    ? 'Crear serie de citas'
                                    : widget
                                              .workspaceScope
                                              ?.createsPreconsultation ==
                                          true
                                    ? 'Generar enlace de preconsulta'
                                    : widget.workspaceScope?.recipeTemplate ==
                                              true &&
                                          widget.id == null
                                    ? 'Crear plantilla de receta'
                                    : widget.workspaceScope?.manual == true &&
                                          widget.id == null
                                    ? 'Registrar manual PDF'
                                    : widget.id == null
                                    ? 'Crear ${widget.resource.label}'
                                    : 'Guardar cambios',
                              ),
                            ),
                        ],
                      ],
                    ),
                  ),
          ),
        ),
      ),
    );
  }

  Widget _sectionCard(ClinicalFormSection section) {
    final fields = <Widget>[
      for (final field in section.fields)
        if (_invoiceFieldVisible(field))
          Padding(
            padding: const EdgeInsets.only(bottom: 18),
            child: _field(field),
          ),
    ];
    if (fields.isEmpty) return const SizedBox.shrink();
    final folded =
        widget.invoiceActionScope?.action == 'edit' &&
        section.title.toLowerCase().contains('generales');
    return ClinicCard(
      child: folded
          ? ExpansionTile(
              tilePadding: EdgeInsets.zero,
              title: Text(
                section.title,
                style: const TextStyle(
                  fontSize: 18,
                  fontWeight: FontWeight.w800,
                ),
              ),
              children: fields,
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  section.title,
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 18),
                ...fields,
              ],
            ),
    );
  }

  Widget _linkedCreateButtons() {
    final enabled =
        _state.editable &&
        !_confirming &&
        widget.session.saveWarning == null &&
        _state.fieldEnabled('accion');
    final offered =
        (_state.definition!.fields
                    .where((f) => f.name == 'accion')
                    .firstOrNull
                    ?.choices ??
                const <ClinicalFormChoice>[])
            .map((v) => v.value)
            .toSet();
    Future<void> send(String action) async {
      if (!enabled) return;
      _state.change('accion', action);
      await _submit();
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (offered.contains('borrador'))
          OutlinedButton(
            key: const Key('native-form-submit'),
            onPressed: enabled ? () => send('borrador') : null,
            child: Text(_state.saving ? 'Guardando…' : 'Guardar borrador'),
          ),
        const SizedBox(height: 12),
        if (offered.contains('finalizar'))
          FilledButton(
            key: const Key('linked-create-finalize'),
            onPressed: enabled ? () => send('finalizar') : null,
            child: const Text('Finalizar sesión'),
          ),
      ],
    );
  }

  Widget _appointmentsAcknowledgment() {
    final result = _state.workspaceResult!.appointments!;
    return ClinicCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            'Citas creadas: ${result.count}',
            key: const Key('appointment-created-count'),
            style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 12),
          const Text(
            'El guardado está confirmado. Los servicios y horarios se procesaron con las reglas originales. No vuelvas a enviar esta atención.',
          ),
          const SizedBox(height: 16),
          FilledButton(
            key: const Key('appointments-created-ack'),
            onPressed: _state.acknowledgeWorkspaceResult,
            child: const Text('Entendido; volver a la agenda'),
          ),
        ],
      ),
    );
  }

  Widget _invoiceDeliveryAcknowledgment() {
    final unknown = _state.workspaceResult!.invoiceDeliveryStatus == 'unknown';
    return Semantics(
      liveRegion: true,
      child: ClinicCard(
        key: const Key('invoice-delivery-result'),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              unknown ? 'Envío sin confirmar' : 'Envío aceptado por WhatsApp',
              style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
            ),
            const SizedBox(height: 12),
            Text(
              unknown
                  ? 'No se pudo confirmar si WhatsApp aceptó el mensaje. No se reenviará este intento ni se habilitará otro envío automáticamente. Consultá el estado antes de continuar.'
                  : 'El proveedor aceptó el mensaje; esto no confirma su entrega al destinatario. Este intento no se volverá a enviar.',
              style: const TextStyle(height: 1.5),
            ),
            const SizedBox(height: 16),
            FilledButton(
              key: const Key('invoice-delivery-ack'),
              onPressed: _state.acknowledgeWorkspaceResult,
              child: const Text('Entendido; volver a la factura'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _workspaceAcknowledgment() {
    final result = _state.workspaceResult!;
    final series = result.series, link = result.preconsultation;
    return Semantics(
      liveRegion: true,
      child: ClinicCard(
        key: const Key('workspace-created-result'),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              series != null
                  ? 'Serie creada: ${series.count} citas'
                  : _state.copied
                  ? 'Enlace copiado'
                  : 'Preconsulta generada',
              style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
            ),
            const SizedBox(height: 12),
            Text(
              series != null
                  ? 'La creación está confirmada. No creés esta serie nuevamente. Podés revisar las citas en la agenda.'
                  : link!.tokenAvailable
                  ? 'El enlace está disponible sólo en esta pantalla autorizada. No se envía ningún mensaje automáticamente.'
                  : 'Este intento ya se había guardado. El enlace no puede recuperarse por seguridad y no se generó otro.',
            ),
            if (link != null) ...[
              const SizedBox(height: 12),
              Text(
                'Vence: ${clinicShortDate(link.expiresAt.toLocal())} · ${clinicTime(link.expiresAt)} (hora del dispositivo).',
              ),
              if (link.tokenAvailable) ...[
                const SizedBox(height: 12),
                if (widget.session.bootstrap!.capabilities.allows(
                  'clinical_delivery_preconsultation',
                )) ...[
                  OutlinedButton.icon(
                    key: const Key('workspace-preconsultation-send'),
                    onPressed:
                        _preconsultationSending ||
                            _preconsultationDelivery != null ||
                            !_state.canCopyPreconsultation
                        ? null
                        : () async {
                            final patientId = widget.workspaceScope?.patientId;
                            if (patientId == null ||
                                !_state.canCopyPreconsultation) {
                              return;
                            }
                            setState(() => _preconsultationSending = true);
                            final receipt = await showClinicalDeliveryComposer(
                              context,
                              session: widget.session,
                              kind: 'preconsultation',
                              patientId: patientId,
                              recordId: link.id,
                              preconsultationUrl: link.url,
                            );
                            if (!mounted || !_state.current) return;
                            setState(() {
                              _preconsultationSending = false;
                              _preconsultationDelivery =
                                  receipt?.status ??
                                  (widget.session.saveWarning?.resource ==
                                          ClinicalFormResource.clinicalDelivery
                                      ? 'unknown'
                                      : null);
                            });
                          },
                    icon: const Icon(Icons.send_outlined),
                    label: Text(switch (_preconsultationDelivery) {
                      'sent' => 'Envío aceptado · no confirma entrega',
                      'unknown' => 'Envío sin confirmar · no repetir',
                      _ => 'Enviar directo por WhatsApp',
                    }),
                  ),
                  const SizedBox(height: 12),
                ],
                FilledButton.icon(
                  key: const Key('workspace-preconsultation-copy'),
                  onPressed: _state.canCopyPreconsultation
                      ? _state.copyPreconsultation
                      : null,
                  icon: const Icon(Icons.copy_outlined),
                  label: Text(
                    _state.copying
                        ? 'Copiando…'
                        : _state.copied
                        ? 'Copiar de nuevo'
                        : 'Copiar enlace',
                  ),
                ),
                if (!_state.canCopyPreconsultation && !_state.copying)
                  const Text('Este enlace ya no está disponible para copiar.'),
              ],
              const SizedBox(height: 12),
              const Text(
                'El enlace no se guarda en el dispositivo. Copiarlo lo coloca en el portapapeles, que puede conservarlo fuera de la app. Al cerrar o perder la autorización se quita de esta pantalla.',
                style: TextStyle(
                  color: ClinicColors.muted,
                  fontSize: 12,
                  height: 1.5,
                ),
              ),
            ],
            const SizedBox(height: 16),
            FilledButton(
              key: const Key('workspace-created-ack'),
              onPressed: _state.copying
                  ? null
                  : _state.acknowledgeWorkspaceResult,
              child: const Text('Entendido; cerrar'),
            ),
          ],
        ),
      ),
    );
  }

  String? _required(ClinicalFormField field, Object? value) {
    if (!field.required || field.readOnly || !_state.fieldEnabled(field.name)) {
      return null;
    }
    if (value == null ||
        value == '' ||
        value == false ||
        (value is List && value.isEmpty)) {
      return 'Este campo es obligatorio.';
    }
    return null;
  }

  bool _longLegacy(ClinicalFormField field) {
    final limit = field.maxLength == null || field.maxLength! > 16000
        ? 16000
        : field.maxLength!;
    return widget.id != null &&
        field.value is String &&
        (field.value as String).length > limit;
  }

  bool _invoiceFieldVisible(ClinicalFormField field) {
    final condition = field.enabledIf;
    return widget.invoiceActionScope == null ||
        condition == null ||
        _state.values[condition.field] == condition.value;
  }

  Widget _field(ClinicalFormField field) {
    if (widget.linkedCreateScope != null && field.name == 'accion') {
      return const SizedBox.shrink();
    }
    if (!_invoiceFieldVisible(field)) {
      // The unselected payment mode stays private in RAM, not in the payload.
      return const SizedBox.shrink();
    }
    if (_state.definition!.uploads.any(
      (upload) => upload.field == field.name,
    )) {
      return const SizedBox.shrink();
    }
    final value = _state.values[field.name],
        errors = _state.fieldErrors[field.name]?.join('\n');
    final enabled = _state.editable && _state.fieldEnabled(field.name);
    final label = '${field.label}${field.required ? ' *' : ''}';
    final decoration = InputDecoration(
      labelText: label,
      helperText: field.helpText,
      helperMaxLines: 5,
      errorText: errors,
      errorMaxLines: 5,
      counterText: '',
    );
    if (field.readOnly || field.type == 'unsupported' || _longLegacy(field)) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            field.label,
            style: const TextStyle(color: ClinicColors.muted, fontSize: 12),
          ),
          const SizedBox(height: 6),
          Text(
            _longLegacy(field)
                ? 'Este campo contiene texto extenso. Se conserva íntegro y no se edita desde esta pantalla.'
                : field.type == 'unsupported'
                ? 'Disponible en el sistema. Su valor se conserva.'
                : field.value is ClinicalRelationOption
                ? (field.value as ClinicalRelationOption).label
                : field.value is bool
                ? (field.value == true ? 'Sí' : 'No')
                : '${field.value ?? ''}',
            style: const TextStyle(fontWeight: FontWeight.w700),
          ),
          if (field.helpText != null)
            Text(
              field.helpText!,
              style: const TextStyle(color: ClinicColors.muted, fontSize: 12),
            ),
        ],
      );
    }
    if (field.type == 'boolean') {
      return FormField<bool>(
        key: ValueKey('native-field-${field.name}'),
        initialValue: value == true,
        validator: (_) => errors ?? _required(field, _state.values[field.name]),
        builder: (state) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            SwitchListTile.adaptive(
              contentPadding: EdgeInsets.zero,
              title: Text(
                label,
                style: const TextStyle(fontWeight: FontWeight.w700),
              ),
              subtitle: field.helpText == null ? null : Text(field.helpText!),
              value: _state.values[field.name] == true,
              onChanged: enabled
                  ? (value) {
                      state.didChange(value);
                      _state.change(field.name, value);
                    }
                  : null,
            ),
            if (state.errorText != null)
              Text(
                state.errorText!,
                style: const TextStyle(color: ClinicColors.danger),
              ),
          ],
        ),
      );
    }
    if (field.type == 'choice') {
      final selected =
          value is String &&
              field.choices.any((choice) => choice.value == value)
          ? value
          : null;
      return DropdownButtonFormField<String>(
        key: ValueKey('native-field-${field.name}'),
        initialValue: selected,
        isExpanded: true,
        decoration: decoration,
        style: Theme.of(context).textTheme.bodyMedium,
        items: [
          for (final choice in field.choices)
            DropdownMenuItem(value: choice.value, child: Text(choice.label)),
        ],
        validator: (value) => errors ?? _required(field, value),
        onChanged: enabled
            ? (value) => _state.change(field.name, value ?? '')
            : null,
      );
    }
    if (field.type == 'multichoice') {
      return FormField<List<String>>(
        key: ValueKey('native-field-${field.name}'),
        initialValue: value is List<String> ? value : const [],
        validator: (_) => errors ?? _required(field, _state.values[field.name]),
        builder: (state) => InputDecorator(
          decoration: decoration.copyWith(errorText: state.errorText),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              for (final choice in field.choices)
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  controlAffinity: ListTileControlAffinity.leading,
                  title: Text(choice.label),
                  value:
                      (_state.values[field.name] as List<String>? ?? const [])
                          .contains(choice.value),
                  onChanged: enabled
                      ? (checked) {
                          final selected = <String>[
                            ...(_state.values[field.name] as List<String>? ??
                                const []),
                          ];
                          if (checked == true) {
                            selected.add(choice.value);
                          } else {
                            selected.remove(choice.value);
                          }
                          state.didChange(selected);
                          _state.change(field.name, selected);
                        }
                      : null,
                ),
            ],
          ),
        ),
      );
    }
    if (field.type == 'relation') {
      final fieldName = field.name,
          fieldLabel = field.label,
          lookupField = field.lookupField!;
      return FormField<ClinicalRelationOption>(
        key: ValueKey('native-field-${field.name}'),
        initialValue: value as ClinicalRelationOption?,
        validator: (_) => errors ?? _required(field, _state.values[field.name]),
        builder: (state) => InputDecorator(
          decoration: decoration.copyWith(errorText: state.errorText),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (value is ClinicalRelationOption)
                Padding(
                  padding: const EdgeInsets.only(bottom: 8),
                  child: Text(
                    value.label,
                    style: const TextStyle(fontWeight: FontWeight.w700),
                  ),
                ),
              OutlinedButton.icon(
                onPressed: enabled
                    ? () async {
                        final option =
                            await showModalBottomSheet<ClinicalRelationOption>(
                              context: context,
                              isScrollControlled: true,
                              useSafeArea: true,
                              builder: (context) => ClinicalRelationPicker(
                                session: widget.session,
                                resource: widget.resource,
                                resourceId: widget.id,
                                label: fieldLabel,
                                lookupField: lookupField,
                                noteScope: widget.noteScope,
                                patientId: widget.patientId,
                                controlScope: widget.controlScope,
                                stockScope: widget.stockScope,
                                workspaceScope: widget.workspaceScope,
                                invoiceActionScope: widget.invoiceActionScope,
                              ),
                            );
                        if (mounted && _state.editable && option != null) {
                          state.didChange(option);
                          _state.change(fieldName, option);
                        }
                      }
                    : null,
                icon: const Icon(Icons.search),
                label: Text(
                  value == null
                      ? 'Buscar ${field.label.toLowerCase()}'
                      : 'Cambiar selección',
                ),
              ),
              if (value != null)
                TextButton(
                  onPressed: enabled
                      ? () {
                          state.didChange(null);
                          _state.change(field.name, null);
                        }
                      : null,
                  child: const Text('Quitar selección'),
                ),
              if (field.name == 'paciente' &&
                  _state.definition?.appointment?.canCreatePatient == true)
                ClinicalAppointmentAuxiliaryButton(
                  controller: _state,
                  kind: 'patient',
                ),
            ],
          ),
        ),
      );
    }
    final dateType = {'date', 'datetime', 'time'}.contains(field.type);
    return TextFormField(
      key: ValueKey('native-field-${field.name}'),
      controller: _text[field.name],
      enabled: enabled,
      readOnly: dateType,
      maxLength: field.maxLength ?? (field.type == 'textarea' ? 16000 : 1000),
      minLines: field.type == 'textarea' ? 3 : 1,
      maxLines: field.type == 'textarea' ? 6 : 1,
      autocorrect: false,
      enableSuggestions: false,
      enableIMEPersonalizedLearning: false,
      autofillHints: const [],
      decoration: decoration.copyWith(
        suffixIcon: dateType ? const Icon(Icons.calendar_month_outlined) : null,
      ),
      keyboardType: switch (field.type) {
        'email' => TextInputType.emailAddress,
        'phone' => TextInputType.phone,
        'integer' => TextInputType.number,
        'decimal' => const TextInputType.numberWithOptions(
          decimal: true,
          signed: true,
        ),
        'textarea' => TextInputType.multiline,
        _ => TextInputType.text,
      },
      validator: (value) => errors ?? _required(field, value),
      onChanged: (value) => _state.change(field.name, value),
      onTap: dateType && enabled ? () => _pickDateTime(field) : null,
    );
  }

  Future<void> _pickDateTime(ClinicalFormField field) async {
    final text = _text[field.name]!.text;
    final fallback = widget.session.selectedDate;
    var date =
        DateTime.tryParse(
          field.type == 'time' ? '${clinicDate(fallback)}T$text' : text,
        ) ??
        fallback;
    if (field.type != 'time') {
      final picked = await showDatePicker(
        context: context,
        initialDate: DateTime(date.year, date.month, date.day),
        firstDate: DateTime(date.year < 1900 ? date.year : 1900),
        lastDate: DateTime(date.year > 2150 ? date.year : 2150, 12, 31),
        helpText: field.label,
        cancelText: 'Cancelar',
        confirmText: 'Seleccionar',
      );
      if (picked == null || !mounted || !_state.editable) return;
      date = DateTime(
        picked.year,
        picked.month,
        picked.day,
        date.hour,
        date.minute,
      );
    }
    if (field.type != 'date') {
      final time = await showTimePicker(
        context: context,
        initialTime: TimeOfDay(hour: date.hour, minute: date.minute),
        helpText: field.label,
        cancelText: 'Cancelar',
        confirmText: 'Seleccionar',
      );
      if (time == null || !mounted || !_state.editable) return;
      date = DateTime(date.year, date.month, date.day, time.hour, time.minute);
    }
    if (!mounted || !_state.editable) return;
    final clock =
        '${date.hour.toString().padLeft(2, '0')}:${date.minute.toString().padLeft(2, '0')}';
    final value = field.type == 'date'
        ? clinicDate(date)
        : field.type == 'time'
        ? clock
        : '${clinicDate(date)}T$clock';
    _text[field.name]!.text = value;
    _state.change(field.name, value);
  }
}

class ClinicalRelationPicker extends StatefulWidget {
  const ClinicalRelationPicker({
    super.key,
    required this.session,
    required this.resource,
    required this.resourceId,
    required this.label,
    required this.lookupField,
    this.noteScope,
    this.patientId,
    this.controlScope,
    this.stockScope,
    this.workspaceScope,
    this.invoiceActionScope,
  });
  final ClinicalSessionController session;
  final ClinicalFormResource resource;
  final String? resourceId;
  final String label;
  final String lookupField;
  final ClinicalNoteScope? noteScope;
  final String? patientId;
  final ClinicalControlScope? controlScope;
  final ClinicalStockScope? stockScope;
  final ClinicalWorkspaceScope? workspaceScope;
  final ClinicalInvoiceActionScope? invoiceActionScope;
  @override
  State<ClinicalRelationPicker> createState() => _ClinicalRelationPickerState();
}

class _ClinicalRelationPickerState extends State<ClinicalRelationPicker> {
  late final ClinicalReadController<ClinicalRelationOption> _items;
  final _search = TextEditingController();
  late final int _scope, _sourceScope;
  bool get _current =>
      widget.session.ready &&
      widget.session.generation == _scope &&
      (!(widget.resource == ClinicalFormResource.appointment ||
              widget.workspaceScope?.sourceScoped == true) ||
          widget.session.sourceGeneration == _sourceScope);
  @override
  void initState() {
    super.initState();
    _scope = widget.session.generation;
    _sourceScope = widget.session.sourceGeneration;
    widget.session.addListener(_privacy);
    _items = ClinicalReadController(
      widget.session,
      (query, date, period, page) => widget.session.api.formOptions(
        widget.resource,
        field: widget.lookupField,
        noteScope: widget.noteScope,
        patientId: widget.patientId,
        controlScope: widget.controlScope,
        stockScope: widget.stockScope,
        workspaceScope: widget.workspaceScope,
        invoiceActionScope: widget.invoiceActionScope,
        resourceId: widget.resourceId,
        query: query,
        page: page,
      ),
      sourceScoped:
          widget.resource == ClinicalFormResource.appointment ||
          widget.workspaceScope?.sourceScoped == true,
    );
    _items.refresh();
  }

  void _privacy() {
    if (!_current) _search.clear();
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _items.dispose();
    _search.clear();
    _search.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_items, widget.session]),
    builder: (context, _) => FractionallySizedBox(
      heightFactor: .85,
      child: Scaffold(
        appBar: AppBar(
          automaticallyImplyLeading: false,
          title: Text('Buscar ${widget.label.toLowerCase()}'),
          actions: [
            IconButton(
              onPressed: () => Navigator.pop(context),
              tooltip: 'Cerrar búsqueda',
              icon: const Icon(Icons.close),
            ),
          ],
        ),
        body: SafeArea(
          top: false,
          child: !_current
              ? const Padding(
                  padding: EdgeInsets.all(22),
                  child: Text('La autorización cambió. Cerrá esta búsqueda.'),
                )
              : ListView(
                  padding: const EdgeInsets.all(16),
                  children: [
                    TextField(
                      key: const Key('native-relation-search'),
                      controller: _search,
                      maxLength: 100,
                      autocorrect: false,
                      enableSuggestions: false,
                      enableIMEPersonalizedLearning: false,
                      autofillHints: const [],
                      decoration: const InputDecoration(
                        hintText: 'Buscar por nombre...',
                        prefixIcon: Icon(Icons.search),
                        counterText: '',
                      ),
                      onChanged: _items.search,
                    ),
                    const SizedBox(height: 16),
                    ClinicReadFeedback(
                      status: ClinicReadStatus(
                        loading: _items.loading,
                        error: _items.failure?.message,
                        onRetry: _items.refresh,
                      ),
                    ),
                    if (_items.data != null) ...[
                      for (final item in _items.data!.items)
                        Card(
                          child: ListTile(
                            title: Text(item.label),
                            trailing: const Icon(Icons.chevron_right),
                            onTap: () => Navigator.pop(context, item),
                          ),
                        ),
                      if (_items.data!.items.isEmpty)
                        const Padding(
                          padding: EdgeInsets.all(18),
                          child: Text('No encontramos resultados autorizados.'),
                        ),
                      ClinicReadPager(
                        status: ClinicReadStatus(
                          page: _items.data!.page,
                          total: _items.data!.total,
                          onNext: _items.data!.nextPage == null
                              ? null
                              : _items.nextPage,
                          onPrevious: _items.data!.page == 1
                              ? null
                              : _items.previousPage,
                        ),
                      ),
                    ],
                  ],
                ),
        ),
      ),
    ),
  );
}
