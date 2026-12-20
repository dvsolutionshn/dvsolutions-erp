import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_delivery_models.dart';
import '../clinical_delivery_state.dart';
import '../clinical_record_state.dart';
import '../clinical_save_warning.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';

String clinicalDeliveryChannelLabel(String channel) => switch (channel) {
  'correo' => 'Correo electrónico',
  'whatsapp_manual' => 'WhatsApp con enlaces · copiar texto',
  _ => 'WhatsApp de la clínica',
};

Future<ClinicalDeliveryReceipt?> showClinicalDelivery(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalDeliveryScope scope,
  String? preconsultationUrl,
}) async {
  final transient = ClinicalDeliveryTransientInput(preconsultationUrl);
  preconsultationUrl = null;
  try {
    return await showModalBottomSheet<ClinicalDeliveryReceipt>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      isDismissible: false,
      enableDrag: false,
      builder: (_) => FractionallySizedBox(
        heightFactor: .96,
        child: ClinicalDeliveryScreen(
          session: session,
          scope: scope,
          transientInput: transient,
        ),
      ),
    );
  } finally {
    transient.clear();
  }
}

class ClinicalDeliveryScreen extends StatefulWidget {
  const ClinicalDeliveryScreen({
    super.key,
    required this.session,
    required this.scope,
    this.transientInput,
  });
  final ClinicalSessionController session;
  final ClinicalDeliveryScope scope;
  final ClinicalDeliveryTransientInput? transientInput;
  @override
  State<ClinicalDeliveryScreen> createState() => _ClinicalDeliveryScreenState();
}

class _ClinicalDeliveryScreenState extends State<ClinicalDeliveryScreen> {
  late final ClinicalDeliveryController _state;
  @override
  void initState() {
    super.initState();
    _state = ClinicalDeliveryController(
      widget.session,
      widget.scope,
      transientInput: widget.transientInput,
    );
    unawaited(_state.load());
  }

  @override
  void dispose() {
    _state.dispose();
    super.dispose();
  }

  Future<void> _confirm() async {
    if (!_state.canSend) return;
    final form = _state.definition!;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AnimatedBuilder(
        animation: _state,
        builder: (context, _) =>
            !_state.current || !identical(form, _state.definition)
            ? AlertDialog(
                title: const Text('El acceso cambió'),
                content: const Text(
                  'Se quitaron los datos del envío. No se enviará nada desde esta confirmación.',
                ),
                actions: [
                  TextButton(
                    onPressed: () => Navigator.pop(context, false),
                    child: const Text('Cerrar'),
                  ),
                ],
              )
            : AlertDialog(
                scrollable: true,
                title: Text(form.confirmation.title),
                content: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(form.confirmation.message),
                    const SizedBox(height: 14),
                    Text(
                      clinicalDeliveryChannelLabel(form.scope.channel),
                      style: const TextStyle(fontWeight: FontWeight.w800),
                    ),
                    Text(form.patientName),
                    Text(
                      form.recipient.isEmpty
                          ? 'Sin número visible'
                          : form.recipient,
                    ),
                    const SizedBox(height: 12),
                    for (final document in form.documents)
                      Text('• ${document.label}'),
                    const SizedBox(height: 12),
                    Text(
                      form.scope.channel == 'whatsapp_manual'
                          ? 'Sólo se prepara texto para copiar. La app no lo envía.'
                          : 'La aceptación del proveedor no confirma entrega ni lectura.',
                    ),
                  ],
                ),
                actions: [
                  TextButton(
                    onPressed: () => Navigator.pop(context, false),
                    child: const Text('Volver sin enviar'),
                  ),
                  FilledButton(
                    key: const Key('clinical-delivery-confirm'),
                    onPressed: () => Navigator.pop(context, true),
                    child: Text(form.confirmation.confirmLabel),
                  ),
                ],
              ),
      ),
    );
    if (!mounted ||
        confirmed != true ||
        !_state.canSend ||
        !identical(form, _state.definition)) {
      return;
    }
    await _state.send(confirmationAccepted: true);
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _state,
    builder: (context, _) {
      if (!_state.current) {
        return Center(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Text(
                  'El acceso cambió. Los datos del envío se quitaron.',
                ),
                TextButton(
                  onPressed: () => Navigator.pop(context),
                  child: const Text('Cerrar'),
                ),
              ],
            ),
          ),
        );
      }
      final form = _state.definition, result = _state.result;
      return PopScope(
        canPop: !_state.sending && !_state.copying,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    form?.title ?? 'Envío clínico',
                    style: const TextStyle(
                      fontSize: 25,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar',
                  onPressed: _state.sending || _state.copying
                      ? null
                      : () => Navigator.pop(context, result),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            Text(
              widget.session.bootstrap!.company.name,
              style: const TextStyle(color: ClinicColors.muted),
            ),
            const SizedBox(height: 14),
            if (widget.session.saveWarning != null)
              ClinicalSaveWarningBanner(session: widget.session),
            if (_state.loading || _state.sending)
              Padding(
                padding: const EdgeInsets.all(16),
                child: Column(
                  children: [
                    const CircularProgressIndicator(),
                    const SizedBox(height: 12),
                    Text(
                      _state.sending
                          ? 'Envío en curso. No cierres ni repitas la operación.'
                          : 'Consultando información autorizada…',
                    ),
                  ],
                ),
              ),
            if (form != null) ...[
              ClinicCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Text(
                      form.patientName,
                      style: const TextStyle(
                        fontSize: 21,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    const SizedBox(height: 10),
                    Text(clinicalDeliveryChannelLabel(form.scope.channel)),
                    const SizedBox(height: 8),
                    const Text(
                      'Destinatario revisado',
                      style: TextStyle(fontWeight: FontWeight.w800),
                    ),
                    Text(
                      form.recipient.isEmpty
                          ? 'No se muestra un número para esta opción manual.'
                          : form.recipient,
                    ),
                    if (form.recipientMasked)
                      const Text(
                        'El contacto se muestra protegido según tus permisos.',
                        style: TextStyle(
                          color: ClinicColors.muted,
                          fontSize: 12,
                        ),
                      ),
                  ],
                ),
              ),
              if (form.warning.isNotEmpty)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 12),
                  child: Text(form.warning),
                ),
              if (!_state.attempted)
                for (final field in form.recipientFields)
                  Padding(
                    padding: const EdgeInsets.only(top: 14),
                    child: TextFormField(
                      key: ValueKey(
                        'delivery-recipient-${field.name}-${form.revision}',
                      ),
                      initialValue: _state.recipientValues[field.name],
                      enabled: !_state.busy && !_state.blocked,
                      keyboardType: field.type == 'email'
                          ? TextInputType.emailAddress
                          : TextInputType.phone,
                      maxLength: field.type == 'email' ? 254 : 80,
                      decoration: InputDecoration(
                        labelText: field.label,
                        helperText:
                            'Revisá el destinatario antes de confirmar.',
                      ),
                      onChanged: (value) =>
                          _state.changeRecipient(field.name, value),
                    ),
                  ),
              if (_state.needsPreview && !_state.attempted)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton(
                    key: const Key('clinical-delivery-preview'),
                    onPressed: _state.busy ? null : _state.previewRecipient,
                    child: const Text('Revisar destinatario actualizado'),
                  ),
                ),
              const SizedBox(height: 14),
              ClinicCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    const Text(
                      'Documentos y contenido',
                      style: TextStyle(
                        fontSize: 18,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    const SizedBox(height: 8),
                    for (final document in form.documents)
                      Padding(
                        padding: const EdgeInsets.only(top: 8),
                        child: Text('• ${document.label}'),
                      ),
                  ],
                ),
              ),
            ],
            if (result != null) ...[
              const SizedBox(height: 14),
              _receipt(result, form!),
            ],
            if (_state.failure != null)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 14),
                child: Text(
                  _state.ambiguous
                      ? 'No se confirmó el envío. Puede haberse realizado. Verificá el canal antes de decidir cualquier envío manual; la app no repetirá este intento.'
                      : _state.failure!.code == 'delivery_sent'
                      ? 'Este envío ya tiene un resultado registrado en esta sesión. No se repetirá.'
                      : _state.failure!.message,
                  key: const Key('clinical-delivery-error'),
                  style: const TextStyle(color: ClinicColors.danger),
                ),
              ),
            if (!_state.attempted && form != null) ...[
              const SizedBox(height: 14),
              FilledButton.icon(
                key: const Key('clinical-delivery-send'),
                onPressed: _state.canSend ? _confirm : null,
                icon: Icon(
                  form.scope.channel == 'whatsapp_manual'
                      ? Icons.edit_note
                      : Icons.send_outlined,
                ),
                label: Text(form.submitLabel),
              ),
            ],
            if (!_state.attempted &&
                !_state.blocked &&
                form == null &&
                !_state.busy &&
                _state.failure != null)
              OutlinedButton(
                onPressed: _state.load,
                child: const Text('Volver a consultar'),
              ),
            if (_state.attempted && form != null)
              Padding(
                padding: const EdgeInsets.only(top: 14),
                child: OutlinedButton.icon(
                  key: const Key('clinical-delivery-status'),
                  onPressed: _state.busy ? null : _state.refreshStatus,
                  icon: const Icon(Icons.refresh),
                  label: const Text('Consultar estado · no vuelve a enviar'),
                ),
              ),
            const SizedBox(height: 14),
            const Text(
              'Compartir un archivo con el sistema o copiar texto son opciones distintas del envío automático.',
              style: TextStyle(
                color: ClinicColors.muted,
                fontSize: 12,
                height: 1.5,
              ),
            ),
            const SizedBox(height: 18),
            OutlinedButton(
              key: const Key('clinical-delivery-close'),
              onPressed: _state.sending || _state.copying
                  ? null
                  : () => Navigator.pop(context, result),
              child: Text(
                _state.attempted ? 'Entendido; cerrar' : 'Volver sin enviar',
              ),
            ),
          ],
        ),
      );
    },
  );

  Widget _receipt(
    ClinicalDeliveryReceipt result,
    ClinicalDeliveryDefinition form,
  ) {
    final labels = {for (final doc in form.documents) doc.key: doc.label};
    return Semantics(
      liveRegion: true,
      child: ClinicCard(
        key: const Key('clinical-delivery-receipt'),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              switch (result.status) {
                'sent' => 'Envío aceptado',
                'partial' => 'Envío parcial',
                'prepared' => 'Texto preparado · aún no enviado',
                _ => 'Envío sin confirmar',
              },
              style: const TextStyle(fontSize: 21, fontWeight: FontWeight.w800),
            ),
            const SizedBox(height: 12),
            Text(
              result.status == 'prepared'
                  ? 'La app no envió estos documentos. Copiar el texto no confirma que lo compartiste.'
                  : 'Aceptados por el proveedor: ${result.acceptedCount}. Esto no confirma entrega ni lectura. No se repetirá el envío automáticamente.',
            ),
            for (final item in result.items)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Text(
                  '${labels[item.key]} · ${switch (item.status) {
                    'sent' => 'Aceptado por el proveedor',
                    'not_attempted' => 'No intentado',
                    'prepared' => 'Preparado; no enviado',
                    _ => 'Sin confirmar',
                  }}',
                ),
              ),
            if (result.status == 'prepared') ...[
              const SizedBox(height: 14),
              if (result.preparedText != null)
                OutlinedButton.icon(
                  key: const Key('clinical-delivery-copy'),
                  onPressed: _state.canCopy ? _state.copy : null,
                  icon: const Icon(Icons.copy_outlined),
                  label: Text(
                    _state.copied
                        ? 'Copiar texto de nuevo'
                        : 'Copiar texto preparado',
                  ),
                ),
              Text(
                result.preparedText == null
                    ? 'El texto no puede recuperarse desde el historial o al volver a consultar el estado.'
                    : 'El texto sólo existe en esta pantalla. Copiarlo lo coloca en el portapapeles, que puede conservarlo fuera de la app.',
                style: const TextStyle(
                  color: ClinicColors.muted,
                  fontSize: 12,
                  height: 1.5,
                ),
              ),
            ],
            if (_state.ambiguous)
              const Padding(
                padding: EdgeInsets.only(top: 14),
                child: Text(
                  'El aviso de envío sin confirmar se conserva. Consultar el estado no autoriza ni realiza otro envío.',
                ),
              ),
          ],
        ),
      ),
    );
  }
}

Future<ClinicalDeliveryChoice?> chooseClinicalDeliveryOption(
  BuildContext context, {
  required ClinicalSessionController session,
  required String kind,
  required String field,
  String? patientId,
}) => showModalBottomSheet<ClinicalDeliveryChoice>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (_) => FractionallySizedBox(
    heightFactor: .90,
    child: _DeliveryOptionPicker(
      session: session,
      kind: kind,
      field: field,
      patientId: patientId,
    ),
  ),
);

class _DeliveryOptionPicker extends StatefulWidget {
  const _DeliveryOptionPicker({
    required this.session,
    required this.kind,
    required this.field,
    this.patientId,
  });
  final ClinicalSessionController session;
  final String kind, field;
  final String? patientId;
  @override
  State<_DeliveryOptionPicker> createState() => _DeliveryOptionPickerState();
}

class _DeliveryOptionPickerState extends State<_DeliveryOptionPicker> {
  late final ClinicalScopedRead<ClinicalDeliveryChoices> _read;
  final _search = TextEditingController();
  Timer? _debounce;
  int _page = 1;
  String _query = '';
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.deliveryChoices(
        widget.kind,
        field: widget.field,
        patientId: widget.patientId,
        query: _query,
        page: _page,
      ),
    );
    widget.session.addListener(_privacy);
    unawaited(_read.load());
  }

  void _privacy() {
    if (!_read.current) {
      _search.clear();
      _query = '';
      _debounce?.cancel();
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _debounce?.cancel();
    _search.clear();
    _search.dispose();
    _read.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final data = _read.data;
      return Column(
        children: [
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        widget.field == 'patient'
                            ? 'Elegir paciente'
                            : 'Elegir documento',
                        style: const TextStyle(
                          fontSize: 23,
                          fontWeight: FontWeight.w800,
                        ),
                      ),
                    ),
                    IconButton(
                      tooltip: 'Cerrar',
                      onPressed: () => Navigator.pop(context),
                      icon: const Icon(Icons.close),
                    ),
                  ],
                ),
                TextField(
                  controller: _search,
                  decoration: const InputDecoration(
                    labelText: 'Buscar',
                    prefixIcon: Icon(Icons.search),
                  ),
                  onChanged: (value) {
                    _debounce?.cancel();
                    _debounce = Timer(const Duration(milliseconds: 350), () {
                      _query = value;
                      _page = 1;
                      unawaited(_read.load());
                    });
                  },
                ),
                ClinicReadFeedback(
                  status: ClinicReadStatus(
                    loading: _read.loading,
                    error: _read.failure?.message,
                    onRetry: _read.load,
                  ),
                ),
              ],
            ),
          ),
          Expanded(
            child: ListView.builder(
              itemCount: data?.items.length ?? 0,
              itemBuilder: (context, index) {
                final item = data!.items[index];
                return ListTile(
                  title: Text(item.label),
                  trailing: const Icon(Icons.chevron_right),
                  onTap: () => Navigator.pop(context, item),
                );
              },
            ),
          ),
          if (data != null)
            ClinicReadPager(
              status: ClinicReadStatus(
                page: data.page,
                total: data.total,
                onPrevious: data.page > 1
                    ? () {
                        _page--;
                        unawaited(_read.load());
                      }
                    : null,
                onNext: data.nextPage != null
                    ? () {
                        _page = data.nextPage!;
                        unawaited(_read.load());
                      }
                    : null,
              ),
            ),
        ],
      );
    },
  );
}
