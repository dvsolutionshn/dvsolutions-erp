/// A one-response secret held only by the active in-memory generation flow.
class ClinicalRegistrationLink {
  const ClinicalRegistrationLink({
    required this.id,
    required this.tokenAvailable,
    required this.url,
    required this.expiresAt,
  });
  final String id;
  final bool tokenAvailable;
  final String? url;
  final DateTime expiresAt;
}
