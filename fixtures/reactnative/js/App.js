import React, {useEffect, useRef, useState} from 'react';
import {BackHandler, FlatList, Linking, Pressable, StatusBar, StyleSheet, Text, TextInput, TouchableOpacity, View} from 'react-native';

// Measurement only: the same controls and counters as measure/probe, with in-window navigation.
const ROWS = Array.from({length: 60}, (_, n) => n);
const ZERO = {plain: 0, single: 0, longs: 0, row: -1, depth: 0};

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
  const config = useRef({slow: 0, late: 200});
  const depth = useRef(0);
  depth.current = state.depth;
  const add = key => setState(s => ({...s, [key]: s[key] + 1}));

  useEffect(() => {
    const open = url => {
      const q = query(url);
      config.current = {slow: q.slow || 0, late: q.late || 200};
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

  const status = `p=${state.plain} s=${state.single} d=0 l=${state.longs} row=${state.row} depth=${state.depth}`;
  return (
    <View style={styles.screen}>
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
      <FlatList testID="list" style={styles.list} data={ROWS} keyExtractor={n => String(n)} renderItem={({item}) => (
        <TouchableOpacity testID={`row-${item}`} style={styles.row} onPress={() => setState(s => ({...s, row: item}))}><Text>{`Row ${item}`}</Text></TouchableOpacity>
      )} />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {flex: 1, paddingTop: (StatusBar.currentHeight ?? 0) + 20, paddingBottom: 50, paddingHorizontal: 8, backgroundColor: '#fff'},
  button: {height: 44, justifyContent: 'center', backgroundColor: '#dde', marginBottom: 4},
  input: {height: 44, borderWidth: 1},
  list: {flex: 1},
  row: {height: 48, justifyContent: 'center'},
});
