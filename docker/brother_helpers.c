/*
 * Ersatz für die von Ghidra erzeugten Pseudofunktionen, die
 * libbrscandec/brother_chreso.c aufruft, im brscan-Quelltext aber nie
 * definiert sind. Ohne diese Definitionen lädt scanimage die Bibliothek
 * nicht („undefined symbol: ZEXT816“).
 */
#include <stdint.h>
#include <string.h>

__int128 ZEXT816(int64_t val)
{
  return (unsigned __int128)(uint64_t)val;
}

__int128 ZEXT416(int32_t val)
{
  return (unsigned __int128)(uint32_t)val;
}

int64_t SUB168(__int128 val1, int64_t val2)
{
  unsigned __int128 value = (unsigned __int128)val1;
  return val2 == 0 ? (int64_t)(uint64_t)value : (int64_t)(uint64_t)(value >> 64);
}

__int128 CONCAT88(int64_t val1, int64_t val2)
{
  return ((unsigned __int128)(uint64_t)val1 << 64) | (uint64_t)val2;
}

__int128 movlpd(__int128 val1, double val2)
{
  uint64_t low;
  memcpy(&low, &val2, sizeof(low));
  return ((unsigned __int128)val1 & ((unsigned __int128)~0ULL << 64)) | low;
}
