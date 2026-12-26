import React, {useEffect, useRef, useState} from 'react';
import {BackHandler, FlatList, Linking, Pressable, ScrollView, StatusBar, StyleSheet, Text, TextInput, TouchableOpacity, View} from 'react-native';

// Measurement only: the same controls and counters as measure/probe, with in-window navigation.
const range = length => Array.from({length}, (_, n) => n);
const ZERO = {plain: 0, single: 0, longs: 0, row: -1, taps: 0, depth: 0};

function query(url) {
  const out = {};
  const part = (url || '').split('?')[1] || '';
  part.split('&').forEach(p => { const [k, v] = p.split('='); if (k) { out[k] = Number(v); } });
  return out;
}

export default function App() {
  const [state, setState] = useState(ZERO);
  const [value, setValue] = useState('');
  const [lateText, setLateText] = useState('');
  const [list, setList] = useState({rows: 60, eager: 0, nested: 0});
  const config = useRef({slow: 0, late: 200});
  const depth = useRef(0);
  depth.current = state.depth;
  const add = key => setState(s => ({...s, [key]: s[key] + 1}));

  useEffect(() => {
    const open = url => {
      const q = query(url);
      config.current = {slow: q.slow || 0, late: q.late || 200};
      setList(l => ({rows: q.rows || l.rows, eager: q.eager ?? l.eager, nested: q.nested ?? l.nested, edge: q.edge ?? l.edge}));
      if (q.reset === 1) { setValue(''); setLateText(''); }
      setState(s => ({...(q.reset === 1 ? ZERO : s), depth: q.depth || 0}));
    };
    Linking.getInitialURL().then(url => url && open(url));
    const link = Linking.addEventListener('url', e => open(e.url));
    const back = BackHandler.addEventListener('hardwareBackPress', () => {
      if (depth.current === 0) { return false; }
      setState(s => ({...s, depth: s.depth - 1}));
      return true;
    });
    return () => { link.remove(); back.remove(); };
  }, []);

  const cell = (id, label, n) => (
    <TouchableOpacity key={id} testID={id} style={styles.row} onPress={() => setState(s => ({...s, row: n, taps: s.taps + 1}))}><Text>{label}</Text></TouchableOpacity>
  );
  const status = `p=${state.plain} s=${state.single} d=0 l=${state.longs} row=${state.row} rt=${state.taps} depth=${state.depth}`;
  return (
    <View style={[styles.screen, list.edge === 1 && {paddingBottom: 0}]}>
      <Text testID="status">{status}</Text>
      <Pressable testID="plain" style={styles.button} onPress={() => {
        const end = Date.now() + config.current.slow;
        while (Date.now() < end) {}
        add('plain');
      }}><Text>Plain</Text></Pressable>
      <Pressable testID="multi" style={styles.button} onPress={() => add('single')} onLongPress={() => add('longs')}><Text>Multi</Text></Pressable>
      <TextInput testID="input" value={value} onChangeText={setValue} style={styles.input} />
      <TouchableOpacity testID="next" style={styles.button} onPress={() => add('depth')}><Text>Open next</Text></TouchableOpacity>
      <TouchableOpacity testID="late" style={styles.button} onPress={() => {
        setLateText('waiting');
        setTimeout(() => setLateText('arrived'), config.current.late);
      }}><Text>Late</Text></TouchableOpacity>
      <Text testID="lateText">{lateText}</Text>
      {list.eager === 1
        ? <ScrollView testID="list" style={styles.list}>{range(list.rows).map(n => <Text key={n} testID={`row-${n}`} style={styles.row}>{`Row ${n}`}</Text>)}</ScrollView>
        : <FlatList testID="list" style={styles.list} data={range(list.rows)} keyExtractor={n => String(n)} renderItem={({item}) => (
          <View>
            {cell(`row-${item}`, `Row ${item}`, item)}
            {list.nested === 1 && item % 4 === 3 && <ScrollView horizontal>{range(12).map(k => cell(`cell-${item}-${k}`, `Cell ${item}.${k}    `, 1000 + k))}</ScrollView>}
            {list.nested === 1 && item === 14 && <ScrollView nestedScrollEnabled style={styles.inner}>{range(12).map(k => cell(`inner-${k}`, `Inner ${k}`, 2000 + k))}</ScrollView>}
          </View>
        )} />}
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {flex: 1, paddingTop: (StatusBar.currentHeight ?? 0) + 20, paddingBottom: 50, paddingHorizontal: 8, backgroundColor: '#fff'},
  button: {height: 44, justifyContent: 'center', backgroundColor: '#dde', marginBottom: 4},
  input: {height: 44, borderWidth: 1},
  list: {flex: 1},
  inner: {height: 110},
  row: {height: 48, justifyContent: 'center'},
});
