/// Offline presentation inventory, NEVER a permission/capability resolver.
/// A connected client must receive its authorized navigation from the server.
class NavigationReference {
  const NavigationReference(this.groups);
  final List<ReferenceGroup> groups;

  factory NavigationReference.fromJson(Map<String, dynamic> document) {
    final reference = document['navigation_reference'] as Map<String, dynamic>;
    if (reference['reference_only'] != true ||
        reference['authorization'] != 'none_reference_only') {
      throw const FormatException('Expected a non-authorizing reference.');
    }
    final entries = reference['entries'] as List<dynamic>;
    if (entries.any((entry) => entry['state'] != 'pending_native')) {
      throw const FormatException(
        'The reference must not claim live functions.',
      );
    }
    return NavigationReference([
      for (final category in reference['categories'] as List<dynamic>)
        ReferenceGroup(
          id: category['id'] as String,
          title: category['pwa_display_name'] as String,
          entries: [
            for (final entry in entries)
              if (entry['category'] == category['source_name'])
                ReferenceEntry(
                  entry['key'] as String,
                  entry['title'] as String,
                ),
          ],
        ),
    ]);
  }
}

class ReferenceGroup {
  const ReferenceGroup({
    required this.id,
    required this.title,
    required this.entries,
  });
  final String id;
  final String title;
  final List<ReferenceEntry> entries;
}

class ReferenceEntry {
  const ReferenceEntry(this.id, this.title);
  final String id;
  final String title;
}
