import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_delivery_models.dart';
import '../clinical_record_state.dart';
import '../clinical_state.dart';
import '../widgets.dart';
import 'clinical_delivery_screen.dart';

/// Independent original reader permission, not inferred from sender access.
class ClinicalDeliveryHistoryPanel extends StatefulWidget {
  const ClinicalDeliveryHistoryPanel({
    super.key,
    required this.session,
    this.patientId,
  });
  final ClinicalSessionController session;
  final String? patientId;
  @override
  State<ClinicalDeliveryHistoryPanel> createState() => _DeliveryHistoryState();
}

class _DeliveryHistoryState extends State<ClinicalDeliveryHistoryPanel> {
  late final ClinicalScopedRead<ClinicalManualDeliveryHistory> _read;
  bool _open = false;
  int _page = 1;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.manualDeliveryHistory(
        patientId: widget.patientId,
        page: _page,
      ),
    );
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current ||
          !widget.session.bootstrap!.capabilities.allows(
            'clinical_delivery_manuals_history',
          )) {
        return const SizedBox.shrink();
      }
      final data = _read.data;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          OutlinedButton(
            key: const Key('clinical-manual-history'),
            onPressed: () {
              setState(() => _open = !_open);
              if (_open) unawaited(_read.load());
            },
            child: Text(
              _open ? 'Ocultar historial de envíos' : 'Historial de envíos',
            ),
          ),
          if (_open) ...[
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            if (data != null) ...[
              if (data.items.isEmpty) const Text('No hay envíos registrados.'),
              for (final item in data.items)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        Text(switch (item.state) {
                          'preparado' => 'Preparado · no enviado por la app',
                          'enviado' => 'Envío registrado',
                          'parcial' => 'Envío parcial registrado',
                          _ => 'Envío fallido registrado',
                        }, style: const TextStyle(fontWeight: FontWeight.w800)),
                        Text(clinicalDeliveryChannelLabel(item.channel)),
                        Text(
                          '${clinicShortDate(DateTime.parse(item.date).toLocal())} · ${clinicTime(DateTime.parse(item.date).toLocal())}',
                        ),
                        for (final doc in item.documents)
                          Text('• ${doc.label}'),
                      ],
                    ),
                  ),
                ),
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
              const Text(
                'Este historial conserva el estado registrado; no confirma entrega o lectura y no recupera enlaces preparados.',
              ),
            ],
          ],
        ],
      );
    },
  );
}
